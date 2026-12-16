"""Nested recovery never reauthorizes an unreceipted outer operation."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_safe_replan_execution as fixtures
import rehearse_outer_nested_disposition as rehearsal
import outer_disposition as disposition
import safe_replan_execution as execution
from split_publication_locks import StalePreparation

r, d = execution.r, execution.d


class OuterNestedDispositionTests(unittest.TestCase):
    def fresh(self):
        helper = fixtures.SafeReplanExecutionTests()
        self.addCleanup(helper.doCleanups)
        return helper.fresh()

    def exercise(self, case, endpoint, generation, advanced):
        locks, plan, sha, args, kwargs = self.fresh()
        result = rehearsal.exercise(locks, plan, sha, *args, case=case, **kwargs)
        self.assertEqual(result["sigkill_exitcode"], -9)
        self.assertEqual(result["generation"], generation)
        self.assertEqual(result["disposition"]["endpoint"], endpoint)
        self.assertEqual(result["disposition"]["endpoint_advanced"], advanced)
        self.assertEqual(result["emergency"]["generation"], result["generation_after_crash"] + 1)
        for k in ("stale_resume_rejected", "old_plan_rejected", "lower_journals_clear",
                  "intent_clear", "publication_unchanged"):
            self.assertTrue(result[k])
        archived = Path(result["disposition"]["archive"]).read_bytes()
        self.assertEqual(d.digest(archived), result["disposition"]["archive_sha256"])
        self.assertEqual(bytes.fromhex(d.decode(archived)["receipt_hex"]),
                         r._json_bytes(result["receipt"]))
        self.assertFalse(result["production_integration"])
        return result

    def test_geo_rollback(self):
        self.exercise("geo-rollback", "old-old", 6, False)

    def test_geo_forward(self):
        self.exercise("geo-forward", "new-old", 6, True)

    def test_module_rollback(self):
        self.exercise("module-rollback", "new-old", 7, False)

    def test_module_forward(self):
        self.exercise("module-forward", "new-new", 7, True)

    def test_geo_preparing(self):
        self.exercise("geo-preparing", "old-old", 6, False)

    def test_module_preparing(self):
        self.exercise("module-preparing", "new-old", 7, False)

    def test_missing_receipt_after_emergency(self):
        self.exercise("missing-receipt", "new-old", 6, True)

    def interrupted(self, locks, plan, sha, args, kwargs, point="before-receipt-geoip"):
        class Stop(Exception):
            pass
        def stop(name):
            if name == point:
                raise Stop
        with self.assertRaises(Stop):
            execution.execute(locks, plan, sha, *args, checkpoint=stop, **kwargs)
        return d.digest((locks.directory / execution.INTENT).read_bytes())

    def selected(self, locks, receipt, sha, args):
        state = locks.capture()
        return (receipt, d.digest(r._json_bytes(state)), sha, *args)

    def test_one_fence_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            receipt = self.interrupted(locks, plan, sha, args, kwargs)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(StalePreparation, "two-fence"):
                disposition.dispose(locks, *self.selected(locks, receipt, sha, args), **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_pending_lower_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            receipt = self.interrupted(locks, plan, sha, args, kwargs, "geo:hot-imported")
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaises(ValueError):
                disposition.dispose(locks, receipt, "0" * 64, sha, *args, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_wrong_receipt_hash(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupted(locks, plan, sha, args, kwargs)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(ValueError, "receipt SHA256 mismatch"):
                disposition.dispose(locks, *self.selected(locks, "0" * 64, sha, args), **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_state_selection_changed(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            receipt = self.interrupted(locks, plan, sha, args, kwargs)
            selection = self.selected(locks, receipt, sha, args)
            with locks.lock("publication"):
                locks.fence()
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(StalePreparation, "Selected current state changed"):
                disposition.dispose(locks, *selection, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_concurrent_fence_at_final_validation(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            receipt = self.interrupted(locks, plan, sha, args, kwargs)
            with locks.lock("publication"):
                locks.fence()
            selection = self.selected(locks, receipt, sha, args)
            def advance(name):
                if name == "validated":
                    with locks.lock("publication"):
                        locks.fence()
            with self.assertRaisesRegex(StalePreparation, "changed during outer disposition"):
                disposition.dispose(locks, *selection, checkpoint=advance, **kwargs)
            self.assertTrue((locks.directory / execution.INTENT).exists())
            self.assertFalse(disposition.archive_path(locks, receipt).exists())

    def test_scratch_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            receipt = self.interrupted(locks, plan, sha, args, kwargs, "receipt-geoip-preparing")
            with locks.lock("publication"):
                locks.fence()
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(ValueError, "Unresolved"):
                disposition.dispose(locks, *self.selected(locks, receipt, sha, args), **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_host_clone(self):
        import test_stale_disposition as fixture
        import rehearse_stale_disposition as stale
        import rehearse_safe_replan as planning
        helper = fixture.DispositionTests()
        self.addCleanup(helper.doCleanups)
        config, locks, sha, report, parent = helper.fresh()
        disposed = stale.rehearsal(config, report, parent)
        prior = parent / "pr65.json"
        prior.write_text(json.dumps(disposed))
        planned = planning.rehearsal(config, prior, d.digest(prior.read_bytes()), parent)
        path = parent / "pr66.json"
        path.write_text(json.dumps(planned))
        report = rehearsal.run(config, path, d.digest(path.read_bytes()), parent, "geo-rollback")
        self.assertEqual(report["result"]["disposition"]["endpoint"], "old-old")
        for k in ("source_unchanged", "prior_unchanged", "origin_unchanged",
                  "cache_inputs_module_unchanged"):
            self.assertTrue(report[k])
        self.assertFalse(report["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_outer_nested_disposition.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
