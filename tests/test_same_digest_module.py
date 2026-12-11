"""Same-digest module commits consume no generation, including crash/replan."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_safe_replan as fixtures
import rehearse_same_digest_module as rehearsal
import integrated_writer as writer
import integrated_disposition as d
import safe_replan as planner
from split_publication_locks import StalePreparation

r = rehearsal.r


class SameDigestModuleTests(unittest.TestCase):
    def exercise(self, case):
        helper = fixtures.SafeReplanTests()
        self.addCleanup(helper.doCleanups)
        locks, args, kwargs = helper.fresh()
        result = rehearsal.exercise(locks, args, kwargs, case)
        self.assertEqual(result["initial_generation"], 4)
        self.assertEqual(result["setup_generation"], 5)
        emergency = case.startswith("emergency-")
        self.assertEqual(result["generation"], 7 if emergency else 6)
        self.assertEqual(result["sigkill_exitcode"], None if case == "normal" else -9)
        self.assertEqual(result["final_state"]["module"], result["initial_token"]["module"])
        self.assertEqual(result["final_state"]["geoip"]["geoip.dat"], result["target"]["geoip"])
        self.assertTrue(result["module_commit_skipped"])
        self.assertTrue(result["intent_clear"])
        self.assertTrue(result["original_archive_unchanged"])
        self.assertEqual(result["stale_rejected"], emergency)
        if emergency:
            expected = "old-same" if case == "emergency-before-geo" else "new-same"
            self.assertEqual(result["disposition"]["endpoint"], expected)
            self.assertEqual(result["replan"]["operations"], ["geoip"] if expected == "old-same" else [])
        else:
            self.assertTrue(result["resume"]["module_noop"])

    def test_normal(self):
        self.exercise("normal")

    def test_kill_before_geo(self):
        self.exercise("kill-before-geo")

    def test_kill_after_geo(self):
        self.exercise("kill-after-geo")

    def test_kill_after_noop(self):
        self.exercise("kill-after-noop")

    def test_emergency_before_geo(self):
        self.exercise("emergency-before-geo")

    def test_emergency_after_geo(self):
        self.exercise("emergency-after-geo")

    def test_host_clone(self):
        import test_stale_disposition as fixture
        import rehearse_stale_disposition as disposition
        import rehearse_safe_replan as planning
        helper = fixture.DispositionTests()
        self.addCleanup(helper.doCleanups)
        config, locks, sha, report, parent = helper.fresh()
        disposed = disposition.rehearsal(config, report, parent)
        prior = parent / "pr65.json"
        prior.write_text(json.dumps(disposed))
        planned = planning.rehearsal(config, prior, d.digest(prior.read_bytes()), parent)
        path = parent / "pr66.json"
        path.write_text(json.dumps(planned))
        result = rehearsal.rehearsal(config, path, d.digest(path.read_bytes()), parent, "emergency-after-geo")
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertEqual(result["disposition"]["endpoint"], "new-same")
        self.assertFalse(result["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_same_digest_module.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
