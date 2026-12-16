"""Outer execution recovery requires an exact durable receipt, never inference."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_safe_replan_execution as fixtures
import rehearse_outer_execution_recovery as rehearsal
import safe_replan_execution as execution
from split_publication_locks import StalePreparation

r, d = execution.r, execution.d


class OuterExecutionRecoveryTests(unittest.TestCase):
    def fresh(self, point="geo:hot-imported"):
        helper = fixtures.SafeReplanExecutionTests()
        self.addCleanup(helper.doCleanups)
        return helper.fresh(point)

    def exercise(self, case, point="geo:hot-imported"):
        locks, plan, sha, args, kwargs = self.fresh(point)
        result = rehearsal.exercise(locks, plan, sha, *args, case=case, **kwargs)
        self.assertEqual(result["sigkill_exitcode"], -9)
        self.assertTrue(result["archive_unchanged"])
        self.assertEqual(result["receipt_sha256"], d.digest(r._json_bytes(result["receipt"])))
        self.assertFalse(result["production_integration"])
        if result["rejected"]:
            self.assertEqual(result["final_state"], result["state_before_resume"])
            self.assertEqual(result["committed_this_call"], [])
            self.assertFalse(result["intent_clear"])
        else:
            self.assertEqual(result["generation"], plan["expected_generation"])
            self.assertEqual(result["operations"], plan["operations"])
            self.assertTrue(result["intent_clear"])
            self.assertEqual(result["final_state"]["geoip"]["geoip.dat"], plan["target"]["geoip"])
            self.assertEqual(result["final_state"]["module"]["module.txt"], plan["target"]["module"])
        return result

    def test_kill_after_intent(self):
        self.assertEqual(self.exercise("intent")["committed_this_call"], ["geoip", "module"])

    def test_kill_after_geo_receipt(self):
        self.assertEqual(self.exercise("geo-receipt")["committed_this_call"], ["module"])

    def test_kill_after_module_receipt(self):
        self.assertEqual(self.exercise("module-receipt")["committed_this_call"], [])

    def test_module_only_receipt(self):
        self.assertEqual(self.exercise("module-only", "module:module.txt")["committed_this_call"], [])

    def test_missing_receipt_fails_closed(self):
        self.assertTrue(self.exercise("missing-receipt")["rejected"])

    def test_torn_receipt_fails_closed(self):
        self.assertTrue(self.exercise("torn-receipt")["rejected"])

    def test_admission_scratch_fails_closed(self):
        self.assertTrue(self.exercise("admission-scratch")["rejected"])

    def test_emergency_invalidates_receipt(self):
        result = self.exercise("emergency")
        self.assertTrue(result["rejected"])
        self.assertEqual(result["emergency"]["generation"], result["interrupted_state"]["generation"] + 1)

    def stop_after_intent(self, locks, plan, sha, args, kwargs):
        class Stop(Exception):
            pass
        def stop(name):
            if name == "intent-committed":
                raise Stop
        with self.assertRaises(Stop):
            execution.execute(locks, plan, sha, *args, checkpoint=stop, **kwargs)

    def test_legacy_intent_rejected(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.stop_after_intent(locks, plan, sha, args, kwargs)
            path = locks.directory / execution.INTENT
            legacy = {"schema_version": 1, "proposal": plan, "proposal_sha256": sha}
            path.write_bytes(r._json_bytes(legacy))
            before = locks.capture()
            with patch.object(locks, "commit", wraps=locks.commit) as commit:
                with self.assertRaisesRegex(ValueError, "Unsupported outer receipt"):
                    execution.resume(locks, sha, *args, **kwargs)
                self.assertEqual(commit.call_count, 0)
            self.assertEqual(locks.capture(), before)

    def test_wrong_resume_selection(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.stop_after_intent(locks, plan, sha, args, kwargs)
            with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                execution.resume(locks, "0" * 64, *args, **kwargs)
            self.assertEqual(locks.capture(), plan["token"])

    def test_invalid_receipt_prefix(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.stop_after_intent(locks, plan, sha, args, kwargs)
            path = locks.directory / execution.INTENT
            value = d.decode(path.read_bytes())
            value["completed"] = ["module"]
            path.write_bytes(r._json_bytes(value))
            with self.assertRaisesRegex(ValueError, "Invalid execution receipt prefix"):
                execution.resume(locks, sha, *args, **kwargs)
            self.assertEqual(locks.capture(), plan["token"])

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
        report = rehearsal.run(config, path, d.digest(path.read_bytes()), parent, "geo-receipt")
        self.assertEqual(report["result"]["committed_this_call"], ["module"])
        for k in ("source_unchanged", "prior_unchanged", "origin_unchanged",
                  "cache_inputs_module_unchanged"):
            self.assertTrue(report[k])
        self.assertFalse(report["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_outer_execution_recovery.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
