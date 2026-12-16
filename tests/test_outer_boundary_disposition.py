"""Boundary and execution scratch archival never infers writer authority."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_safe_replan_execution as fixtures
import rehearse_outer_boundary_disposition as rehearsal
import outer_disposition as outer
import outer_scratch_disposition as scratch
from split_publication_locks import StalePreparation

e, r, d = outer.execution, outer.r, outer.d


class OuterBoundaryDispositionTests(unittest.TestCase):
    def fresh(self):
        helper = fixtures.SafeReplanExecutionTests()
        self.addCleanup(helper.doCleanups)
        return helper.fresh()

    def exercise(self, case, endpoint, generation):
        locks, plan, sha, args, kwargs = self.fresh()
        result = rehearsal.exercise(locks, plan, sha, *args, case=case, **kwargs)
        self.assertEqual(result["crash"]["sigkill_exitcode"], -9)
        self.assertEqual(result["generation"], generation)
        self.assertEqual(result["disposition"]["endpoint"], endpoint)
        self.assertEqual(result["old_plan_rejected"], case != "admission-scratch")
        self.assertTrue(result["retry_read_only"])
        self.assertTrue(result["intent_clear"])
        self.assertTrue(result["publication_unchanged"])
        self.assertFalse(result["production_integration"])
        self.assertFalse(result["disposition"]["publication_authorized"])
        return result

    def test_missing_receipt(self):
        result = self.exercise("missing-receipt", "new-old", 5)
        self.assertTrue(result["disposition"]["endpoint_advanced"])

    def test_boundary_emergency(self):
        result = self.exercise("emergency", "new-old", 6)
        self.assertFalse(result["disposition"]["endpoint_advanced"])

    def test_admission_scratch(self):
        result = self.exercise("admission-scratch", "old-old", 4)
        self.assertIsNone(result["active_sha256"])
        self.assertEqual(result["disposition"]["classification"], "abandoned-admission")

    def test_torn_receipt(self):
        result = self.exercise("torn-receipt", "new-old", 5)
        self.assertEqual(result["disposition"]["classification"], "uncommitted-next-receipt")
        self.assertEqual(result["execution_scratch"]["completed"], ["geoip"])

    def interrupt(self, locks, plan, sha, args, kwargs, point):
        class Stop(Exception):
            pass
        def stop(name):
            if name == point:
                raise Stop
        with self.assertRaises(Stop):
            e.execute(locks, plan, sha, *args, checkpoint=stop, **kwargs)

    def scratch_selection(self, locks, sha, args):
        active = locks.directory / e.INTENT
        stage = locks.directory / e.STAGE
        return (d.digest(stage.read_bytes()),
                d.digest(active.read_bytes()) if active.exists() else None,
                d.digest(r._json_bytes(locks.capture())), sha, *args)

    def stop_disposition(self, locks, selection, kwargs, point):
        class Stop(Exception):
            pass
        def stop(name):
            if name == point:
                raise Stop
        with self.assertRaises(Stop):
            scratch.dispose(locks, *selection, checkpoint=stop, **kwargs)

    def scratch_retry(self, point):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "receipt-geoip-preparing")
            selection = self.scratch_selection(locks, sha, args)
            state = locks.capture()
            self.stop_disposition(locks, selection, kwargs, point)
            archive = scratch.archive_path(locks, selection[0])
            saved = archive if archive.exists() else archive.with_suffix(".preparing")
            raw, st = saved.read_bytes(), saved.stat()
            result = scratch.dispose(locks, *selection, **kwargs)
            self.assertEqual(archive.read_bytes(), raw)
            self.assertEqual(archive.stat().st_ino, st.st_ino)
            self.assertEqual(locks.capture(), state)
            self.assertFalse((locks.directory / e.INTENT).exists())
            self.assertFalse((locks.directory / e.STAGE).exists())
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            self.assertEqual(scratch.dispose(locks, *selection, **kwargs), result)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_retry_archive_preparing(self):
        self.scratch_retry("archive-preparing")

    def test_retry_archive_committed(self):
        self.scratch_retry("archive-committed")

    def test_retry_active_removed(self):
        self.scratch_retry("active-removed")

    def test_retry_scratch_removed(self):
        self.scratch_retry("scratch-removed")

    def test_completed_receipt_after_fence(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "receipt-module-committed")
            raw = (locks.directory / e.INTENT).read_bytes()
            with locks.lock("publication"):
                locks.fence()
            state = locks.capture()
            result = outer.dispose(locks, d.digest(raw), d.digest(r._json_bytes(state)),
                                   sha, *args, fence_gap=1, **kwargs)
            self.assertEqual(result["endpoint"], "new-new")
            self.assertIsNone(result["next_operation"])
            self.assertFalse(result["endpoint_advanced"])
            self.assertEqual(locks.capture(), state)

    def test_unfenced_receipt_not_disposed(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "intent-committed")
            raw = (locks.directory / e.INTENT).read_bytes()
            state = locks.capture()
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(StalePreparation, "one-fence"):
                outer.dispose(locks, d.digest(raw), d.digest(r._json_bytes(state)),
                              sha, *args, fence_gap=1, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_malformed_scratch_preserved(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "intent-preparing")
            stage = locks.directory / e.STAGE
            stage.write_bytes(b"partial")
            selection = self.scratch_selection(locks, sha, args)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaises(ValueError):
                scratch.dispose(locks, *selection, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_torn_wrong_prefix_preserved(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "receipt-geoip-preparing")
            stage = locks.directory / e.STAGE
            value = d.decode(stage.read_bytes())
            value["completed"] = ["module"]
            stage.write_bytes(r._json_bytes(value))
            selection = self.scratch_selection(locks, sha, args)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(ValueError, "exactly next"):
                scratch.dispose(locks, *selection, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_scratch_changed_epoch_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "receipt-geoip-preparing")
            with locks.lock("publication"):
                locks.fence()
            selection = self.scratch_selection(locks, sha, args)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(StalePreparation, "scratch does not match"):
                scratch.dispose(locks, *selection, **kwargs)
            self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_wrong_active_hash_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            self.interrupt(locks, plan, sha, args, kwargs, "receipt-geoip-preparing")
            selection = self.scratch_selection(locks, sha, args)
            before = r.evidence_tools.snapshot_files(locks.directory.parent)
            with self.assertRaisesRegex(ValueError, "record SHA256 mismatch"):
                scratch.dispose(locks, selection[0], "0" * 64, *selection[2:], **kwargs)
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
        report = rehearsal.run(config, path, d.digest(path.read_bytes()), parent, "torn-receipt")
        self.assertTrue(report["result"]["retry_read_only"])
        for k in ("source_unchanged", "prior_unchanged", "origin_unchanged",
                  "cache_inputs_module_unchanged"):
            self.assertTrue(report[k])
        self.assertFalse(report["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_outer_boundary_disposition.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
