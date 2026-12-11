"""Real integrated SIGKILL fixtures; disposition never writes public stores."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_integrated_preparation as fixtures
import rehearse_integrated_writer_crash as crash
import rehearse_stale_disposition as rehearsal
import integrated_disposition as d
import integrated_writer as writer
from split_publication_locks import SplitLocks

r = rehearsal.r


class DispositionTests(unittest.TestCase):
    def fresh(self, point="geo:hot-imported", *, resumable=False):
        helper = fixtures.IntegratedPreparationTests()
        self.addCleanup(helper.doCleanups)
        f, sources, _ = helper.fresh()
        def generate(base, config, directory):
            directory.mkdir(exist_ok=True)
        def build(base, config, generated, builder, **kwargs):
            f.f.fake_build(base, config, generated, f.f.converter, **kwargs)
        class Stop(Exception):
            pass
        def stop_after_begin(locks, token, geo, mod, mark, fallback):
            writer.begin(locks, token, geo, mod, mark)
            raise Stop
        def exercise(*args, **kwargs):
            return r.exercise(*args, sources=sources, before_pair=stop_after_begin, **kwargs)
        with patch("generate_asn_groups.generate", side_effect=generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build):
            if resumable:
                with self.assertRaises(Stop):
                    r.concurrent.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root,
                                           builder=f.f.converter, exercise_fn=exercise)
                work, = f.f.root.glob("mmu-concurrent-build-*")
                report_path = None
            else:
                report = crash.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root,
                                         sources, builder=f.f.converter,
                                         crash_point=point, emergency=True)
                work = Path(report["workspace"])
                report_path = f.f.root / "pr64.json"
                report_path.write_text(json.dumps(report))
        config = f.f.config
        locks = SplitLocks(rehearsal.config_for(config, work), work / "baseline-store")
        path = locks.directory / writer.INTENT
        return config, locks, d.digest(path.read_bytes()), report_path, f.f.root

    def accepted(self, point, endpoint, kill=None):
        config, locks, sha, report, parent = self.fresh(point)
        result = rehearsal.rehearsal(config, report, parent, crash_point=kill)
        self.assertEqual(result["result"]["endpoint"], endpoint)
        self.assertEqual(result["result"]["intent_sha256"], sha)
        self.assertEqual(result["sigkill_exitcode"], -9 if kill else None)
        self.assertTrue(result["repeat"]["already_disposed"])
        self.assertTrue(result["exact_intent_archived"])
        self.assertTrue(result["public_unchanged"])
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["prepared_unchanged"])
        self.assertFalse(result["rebuild_invoked"])
        self.assertTrue((locks.directory / writer.INTENT).exists())

    def test_geo_rollback(self):
        self.accepted("geo:hot-imported", "old-old")

    def test_geo_roll_forward(self):
        self.accepted("geo:publication-committed", "new-old")

    def test_module_rollback(self):
        self.accepted("module:module.txt", "new-old")

    def test_module_roll_forward(self):
        self.accepted("module:module-latest.json", "new-new")

    def test_kill_archive_preparing(self):
        self.accepted("geo:cold-imported", "old-old", "archive-preparing")

    def test_kill_archive_committed(self):
        self.accepted("geo:publication-committed", "new-old", "archive-committed")

    def test_kill_intent_removed(self):
        self.accepted("module:module-latest.json", "new-new", "intent-removed")

    def rejected(self, config, locks, sha):
        path = locks.directory / writer.INTENT
        original = path.read_bytes()
        before = r.evidence_tools.snapshot_files(locks.directory)
        with locks.lock("prepare"), self.assertRaises(ValueError):
            d.disposition(locks, sha, config)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(r.evidence_tools.snapshot_files(locks.directory), before)

    def test_resumable_intent_rejected(self):
        config, locks, sha, _, _ = self.fresh(resumable=True)
        self.rejected(config, locks, sha)

    def test_wrong_expected_hash(self):
        config, locks, sha, _, _ = self.fresh()
        self.rejected(config, locks, "0" * 64)

    def test_pending_lower_transaction_rejected(self):
        config, locks, sha, _, _ = self.fresh()
        (locks.directory / r.prepared.PREP).write_bytes(b"partial")
        self.rejected(config, locks, sha)

    def test_corrupt_intent_rejected(self):
        config, locks, sha, _, _ = self.fresh()
        path = locks.directory / writer.INTENT
        record = writer_record = d.decode(path.read_bytes())
        record["geoip_fingerprint"] = "0" * 64
        path.write_bytes(r._json_bytes(writer_record))
        self.rejected(config, locks, d.digest(path.read_bytes()))

    def test_mutated_module_rejected(self):
        config, locks, sha, _, _ = self.fresh()
        path = locks.directory.parent / "geobase/module.txt"
        path.write_bytes(b"tampered")
        self.rejected(config, locks, sha)

    def test_corrupt_archive_retry_rejected(self):
        config, locks, sha, _, _ = self.fresh()
        class Stop(Exception):
            pass
        def stop(name):
            if name == "archive-committed":
                raise Stop
        with locks.lock("prepare"), self.assertRaises(Stop):
            d.disposition(locks, sha, config, checkpoint=stop)
        d.archive_path(locks, sha).write_bytes(b"{}")
        self.rejected(config, locks, sha)

    def test_cloned_cache_requires_exact_original_identity(self):
        config, locks, sha, report, parent = self.fresh()
        source = locks.directory.parent
        clone = Path(tempfile.mkdtemp(prefix="mmu-stale-disposition-", dir=parent))
        shutil.copytree(source, clone, dirs_exist_ok=True)
        snap, cache = clone / "prepared-inputs", clone / "independent-cache"
        origin = source / "independent-cache"
        with self.assertRaises(ValueError):
            d.verify_snapshot_cache(snap, config, cache)
        with self.assertRaises(ValueError):
            d.verify_snapshot_cache(snap, config, cache,
                                    origin=parent / "mmu-concurrent-build-wrong" / "independent-cache")
        expected = json.loads(report.read_bytes())["new"]
        self.assertEqual(d.verify_snapshot_cache(snap, config, cache, origin=origin), expected)
        (cache / "geobase/geoip.dat").write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            d.verify_snapshot_cache(snap, config, cache, origin=origin)


    def test_standalone_cli_bootstrap(self):
        # A fresh interpreter from outside the checkout must not inherit
        # sys.path mutations made by unittest discovery or PYTHONPATH.
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_stale_disposition.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run(
                [sys.executable, "-E", "-s", "-B", str(script), "--help"],
                cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report", proc.stdout)
        self.assertIn("--crash-point", proc.stdout)
