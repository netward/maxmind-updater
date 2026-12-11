"""Exercise actual fenced commits and fail-closed replan interruptions."""
import unittest
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import test_safe_replan as fixtures
import safe_replan as planner
import safe_replan_execution as execution
import integrated_disposition as d
import integrated_writer as writer
from split_publication_locks import StalePreparation

r = execution.r


class SafeReplanExecutionTests(unittest.TestCase):
    def fresh(self, point="geo:hot-imported"):
        helper = fixtures.SafeReplanTests()
        self.addCleanup(helper.doCleanups)
        locks, args, kwargs = helper.fresh(point)
        with locks.lock("prepare"):
            plan = planner.plan(locks, *args, **kwargs)
        sha = d.digest(r._json_bytes(plan))
        return locks, plan, sha, args, kwargs

    def accepted(self, point, operations, generation):
        locks, plan, sha, args, kwargs = self.fresh(point)
        root = locks.directory.parent
        archive = d.archive_path(locks, args[0])
        original = archive.read_bytes()
        before = {name: r.evidence_tools.snapshot_files(root / name)
                  for name in ("independent-cache", "prepared-inputs", "prepared-module")}
        with locks.lock("prepare"), patch.object(locks, "commit", wraps=locks.commit) as commit:
            result = execution.execute(locks, plan, sha, *args, **kwargs)
            self.assertEqual(commit.call_count, len(operations))
            self.assertEqual(locks.capture(), result["final_state"])
        self.assertEqual(result["operations"], operations)
        self.assertEqual(result["generation"], generation)
        self.assertEqual(result["final_state"]["geoip"]["geoip.dat"], plan["target"]["geoip"])
        self.assertEqual(result["final_state"]["module"]["module.txt"], plan["target"]["module"])
        self.assertEqual(archive.read_bytes(), original)
        self.assertFalse((locks.directory / execution.INTENT).exists())
        self.assertFalse((locks.directory / execution.STAGE).exists())
        for name, hashes in before.items():
            self.assertEqual(r.evidence_tools.snapshot_files(root / name), hashes)
        self.assertFalse(result["promotion_authorized"])
        self.assertFalse(result["rebuild_invoked"])

    def test_old_old_two_commits(self):
        self.accepted("geo:hot-imported", ["geoip", "module"], 6)

    def test_new_old_module_only(self):
        self.accepted("module:module.txt", ["module"], 6)

    def test_new_new_no_commit(self):
        self.accepted("module:module-latest.json", [], 5)

    def test_wrong_proposal_hash(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            execution.execute(locks, plan, "0" * 64, *args, **kwargs)
        self.assertFalse((locks.directory / execution.INTENT).exists())

    def test_stale_before_admission(self):
        locks, plan, sha, args, kwargs = self.fresh()
        def checkpoint(name):
            if name == "validated":
                with locks.lock("publication"):
                    locks.fence()
        with locks.lock("prepare"), self.assertRaises(StalePreparation):
            execution.execute(locks, plan, sha, *args, checkpoint=checkpoint, **kwargs)
        self.assertFalse((locks.directory / execution.INTENT).exists())

    def interrupted(self, at, expected_geo, expected_module, fence=False):
        locks, plan, sha, args, kwargs = self.fresh()
        class Stop(Exception):
            pass
        def checkpoint(name):
            if name == at:
                if fence:
                    with locks.lock("publication"):
                        locks.fence()
                else:
                    raise Stop
        with locks.lock("prepare"):
            with self.assertRaises(StalePreparation if fence else Stop):
                execution.execute(locks, plan, sha, *args, checkpoint=checkpoint, **kwargs)
            state = locks.capture()
            self.assertEqual(state["geoip"]["geoip.dat"],
                plan["target"]["geoip"] if expected_geo else plan["token"]["geoip"]["geoip.dat"])
            self.assertEqual(state["module"]["module.txt"],
                plan["target"]["module"] if expected_module else plan["token"]["module"]["module.txt"])
            self.assertTrue((locks.directory / execution.INTENT).is_file())
            with self.assertRaises(ValueError):
                execution.execute(locks, plan, sha, *args, **kwargs)
            with self.assertRaises(ValueError):
                writer.load(locks)

    def test_fence_before_geo(self):
        self.interrupted("before-geoip", False, False, fence=True)

    def test_fence_between_commits(self):
        self.interrupted("after-geoip", True, False, fence=True)

    def test_interruption_after_intent(self):
        self.interrupted("intent-committed", False, False)

    def test_interruption_after_geo(self):
        self.interrupted("after-geoip", True, False)

    def test_interruption_after_module(self):
        self.interrupted("after-module", True, True)

    def test_fence_before_finalize(self):
        self.interrupted("before-finalize", True, True, fence=True)

    def test_host_rehearsal_clones_planning(self):
        import test_stale_disposition as fixture
        import rehearse_stale_disposition as disposition
        import rehearse_safe_replan as planning
        import rehearse_safe_replan_execution as rehearsal
        helper = fixture.DispositionTests()
        self.addCleanup(helper.doCleanups)
        config, locks, sha, report, parent = helper.fresh()
        disposed = disposition.rehearsal(config, report, parent)
        prior = parent / "pr65.json"
        prior.write_text(json.dumps(disposed))
        planned = planning.rehearsal(config, prior, d.digest(prior.read_bytes()), parent)
        path = parent / "pr66.json"
        path.write_text(json.dumps(planned))
        result = rehearsal.rehearsal(config, path, d.digest(path.read_bytes()), parent)
        self.assertEqual(result["result"]["operations"], ["geoip", "module"])
        self.assertEqual(result["result"]["generation"], 6)
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["prior_unchanged"])
        self.assertTrue(result["origin_unchanged"])
        self.assertFalse(result["current_upstream_verified"])

    def test_standalone_execution_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_safe_replan_execution.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
