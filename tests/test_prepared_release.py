"""Prepared release: synthetic converter, real snapshot, lock, import and journal."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_prepared_release as rehearsal
import prepared_release as prepared
import test_fresh_active_refresh as fixtures


class PreparedReleaseTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.FreshActiveRefreshTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        return f

    def execute(self, f, *, corrupt=False):
        def generate(base, config, directory):
            self.assertEqual(base.name, "prepared-inputs")
            self.assertEqual(prepared.mark(base, f.f.config, base / "converter"),
                             prepared.mark(f.f.source, f.f.config, f.f.converter))
            directory.mkdir(exist_ok=True)
        def build(base, config, generated, builder, **kwargs):
            self.assertEqual(builder, base / "converter")
            f.f.fake_build(base, config, generated, f.f.converter, **kwargs)
        original = prepared.seal_release
        def seal(*args):
            result = original(*args)
            if corrupt:
                locks = args[0]
                root = prepared.life.isolated_root(locks.config, locks.store)
                p = root.parent / "prepared-release/cold/report.json"
                p.chmod(0o600)
                p.write_bytes(b"corrupt")
                p.chmod(0o400)
            return result
        with patch("generate_asn_groups.generate", side_effect=generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build), \
                patch.object(prepared, "seal_release", side_effect=seal):
            return rehearsal.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root,
                                        builder=f.f.converter)

    def test_snapshot_stage_fence_and_import(self):
        f = self.fresh()
        result = self.execute(f)
        self.assertTrue(result["snapshot_verified"])
        self.assertTrue(result["stale_commit_rejected"])
        self.assertEqual(result["commit"]["generation"], 2)
        self.assertTrue(result["commit"]["result"]["prepared_import"])
        self.assertEqual(result["audit"]["active"], f.expected)
        self.assertEqual(result["audit"]["pin"], f.expected)

    def test_corrupt_stage_rejected_before_import(self):
        f = self.fresh()
        with self.assertRaisesRegex(ValueError, "Prepared release bytes changed"):
            self.execute(f, corrupt=True)
        work, = f.f.root.glob("mmu-concurrent-build-*")
        for path in ("geobase", "baseline-store"):
            self.assertFalse((work / path / "releases" / f.expected).exists())

    def test_snapshot_rejects_changed_input(self):
        f = self.fresh()
        original = prepared.copy_input
        def copy(src, dst, **kwargs):
            original(src, dst, **kwargs)
            if kwargs.get("executable"):
                f.f.converter.write_bytes(b"changed")
        with patch.object(prepared, "copy_input", side_effect=copy):
            with self.assertRaisesRegex(ValueError, "snapshot mismatch"):
                self.execute(f)
