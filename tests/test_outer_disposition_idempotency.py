"""Repeated outer archival preserves exact bytes, epoch and archive inode."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_safe_replan_execution as fixtures
import rehearse_outer_disposition_idempotency as rehearsal
import outer_disposition as disposition
import safe_replan_execution as execution
from split_publication_locks import StalePreparation

r, d = execution.r, execution.d


class OuterDispositionIdempotencyTests(unittest.TestCase):
    def fresh(self):
        helper = fixtures.SafeReplanExecutionTests()
        self.addCleanup(helper.doCleanups)
        return helper.fresh()

    def exercise(self, point, endpoint, generation):
        locks, plan, sha, args, kwargs = self.fresh()
        result = rehearsal.exercise(locks, plan, sha, *args, case=point, **kwargs)
        retry = result["archival_retry"]
        self.assertEqual(result["sigkill_exitcode"], -9)
        self.assertEqual(retry["sigkill_exitcode"], -9)
        self.assertEqual(retry["crash_point"], point)
        self.assertEqual(result["generation"], generation)
        self.assertEqual(result["disposition"]["endpoint"], endpoint)
        for k in ("archive_bytes_unchanged", "archive_identity_unchanged",
                  "retry_identical", "repeat_read_only", "state_unchanged"):
            self.assertTrue(retry[k])
        self.assertEqual(retry["interrupted_sha256"], result["disposition"]["archive_sha256"])
        self.assertTrue(result["intent_clear"])
        self.assertTrue(result["old_plan_rejected"])

    def test_kill_archive_preparing(self):
        self.exercise("archive-preparing", "old-old", 6)

    def test_kill_archive_committed(self):
        self.exercise("archive-committed", "new-old", 7)

    def test_kill_intent_removed(self):
        self.exercise("intent-removed", "new-new", 7)

    def setup_stale(self, locks, plan, sha, args, kwargs):
        class Stop(Exception):
            pass
        def stop(name):
            if name == "before-receipt-geoip":
                raise Stop
        with self.assertRaises(Stop):
            execution.execute(locks, plan, sha, *args, checkpoint=stop, **kwargs)
        with locks.lock("publication"):
            locks.fence()
        path = locks.directory / execution.INTENT
        receipt_sha = d.digest(path.read_bytes())
        state = locks.capture()
        selection = (receipt_sha, d.digest(r._json_bytes(state)), sha, *args)
        archive = disposition.archive_path(locks, receipt_sha)
        return selection, path, archive, archive.with_suffix(".preparing")

    def stop_archival(self, locks, selection, kwargs, point):
        class Stop(Exception):
            pass
        def stop(name):
            if name == point:
                raise Stop
        with self.assertRaises(Stop):
            disposition.dispose(locks, *selection, checkpoint=stop, **kwargs)

    def assert_rejected_unchanged(self, locks, selection, kwargs, error, message):
        root = locks.directory.parent
        before = r.evidence_tools.snapshot_files(root)
        state = locks.capture()
        with self.assertRaisesRegex(error, message):
            disposition.dispose(locks, *selection, **kwargs)
        self.assertEqual(locks.capture(), state)
        self.assertEqual(r.evidence_tools.snapshot_files(root), before)

    def test_conflicting_scratch_preserved(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            self.stop_archival(locks, selection, kwargs, "archive-preparing")
            stage.write_bytes(b"partial")
            self.assert_rejected_unchanged(locks, selection, kwargs, ValueError, "Conflicting outer disposition scratch")
            self.assertTrue(path.exists())
            self.assertFalse(archive.exists())

    def test_archive_and_scratch_conflict(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            self.stop_archival(locks, selection, kwargs, "archive-committed")
            r.module.write(stage, archive.read_bytes(), 0o600)
            self.assert_rejected_unchanged(locks, selection, kwargs, ValueError, "Conflicting committed archive and scratch")

    def test_unrelated_scratch_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            other = locks.directory / ("disposed-outer-" + "0" * 64 + ".preparing")
            r.module.write(other, b"unrelated", 0o600)
            self.assert_rejected_unchanged(locks, selection, kwargs, ValueError, "Unresolved unrelated disposition scratch")

    def test_retry_after_new_fence_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            self.stop_archival(locks, selection, kwargs, "archive-preparing")
            with locks.lock("publication"):
                locks.fence()
            self.assert_rejected_unchanged(locks, selection, kwargs, StalePreparation, "Selected current state changed")

    def test_archive_only_wrong_epoch_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            disposition.dispose(locks, *selection, **kwargs)
            with locks.lock("publication"):
                locks.fence()
            self.assert_rejected_unchanged(locks, selection, kwargs, StalePreparation, "Selected current state changed")

    def test_corrupt_committed_archive_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            disposition.dispose(locks, *selection, **kwargs)
            value = d.decode(archive.read_bytes())
            value["promotion_authorized"] = True
            archive.write_bytes(r._json_bytes(value))
            self.assert_rejected_unchanged(locks, selection, kwargs, ValueError, "Conflicting outer disposition archive")

    def test_stage_without_active_refused(self):
        locks, plan, sha, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            selection, path, archive, stage = self.setup_stale(locks, plan, sha, args, kwargs)
            self.stop_archival(locks, selection, kwargs, "archive-preparing")
            path.unlink()
            self.assert_rejected_unchanged(locks, selection, kwargs, ValueError, "Expected active receipt or committed archive")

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
        report = rehearsal.run(config, path, d.digest(path.read_bytes()), parent, "archive-preparing")
        self.assertTrue(report["result"]["archival_retry"]["repeat_read_only"])
        for k in ("source_unchanged", "prior_unchanged", "origin_unchanged",
                  "cache_inputs_module_unchanged"):
            self.assertTrue(report[k])
        self.assertFalse(report["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_outer_disposition_idempotency.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
