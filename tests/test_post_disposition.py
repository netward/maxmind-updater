"""Plan from the current verified endpoint without reopening the old writer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_safe_replan_execution as fixtures
import test_stale_disposition as original
import rehearse_stale_disposition as stale
import rehearse_safe_replan as planning
import rehearse_outer_nested_disposition as nested
import rehearse_outer_boundary_disposition as boundary
import rehearse_post_disposition as rehearsal
import post_disposition as fresh
from split_publication_locks import StalePreparation

e, r, d = fresh.e, fresh.r, fresh.d


class PostDispositionTests(unittest.TestCase):
    def disposed(self, case="geo-rollback", runner=nested):
        fixture = fixtures.SafeReplanExecutionTests()
        self.addCleanup(fixture.doCleanups)
        locks, old, sha, args, kwargs = fixture.fresh()
        result = runner.exercise(locks, old, sha, *args, case=case, **kwargs)
        return locks, old, (result["disposition"], sha, *args), kwargs

    def accepted(self, runner, case, endpoint, operations, generation):
        locks, old, args, kwargs = self.disposed(case, runner)
        work = locks.directory.parent
        before = r.evidence_tools.snapshot_files(work)
        with locks.lock("prepare"), patch.object(locks, "commit", side_effect=AssertionError):
            plan = fresh.plan(locks, *args, **kwargs)
            self.assertEqual(fresh.validate_plan(locks, plan, *args, **kwargs), plan)
            self.assertEqual(plan["token"], locks.capture())
            # Even abandoned admission with an unchanged epoch requires
            # explicit provenance and cannot submit the fresh object to PR67.
            with self.assertRaises(StalePreparation):
                e.execute(locks, plan, d.digest(r._json_bytes(plan)), *args[2:], **kwargs)
        self.assertEqual(plan["endpoint"], endpoint)
        self.assertEqual(plan["operations"], operations)
        self.assertEqual(plan["token"]["generation"], generation)
        self.assertEqual(plan["expected_generation"], generation + len(operations))
        self.assertNotEqual(plan, old)
        self.assertEqual(plan["target"], old["target"])
        self.assertEqual(plan["prior_proposal_sha256"], args[1])
        self.assertEqual(plan["disposition_sha256"], args[0]["archive_sha256"])
        self.assertFalse(plan["publication_authorized"])
        self.assertFalse(plan["promotion_authorized"])
        self.assertEqual(before, r.evidence_tools.snapshot_files(work))

    def test_geo_rollback(self):
        self.accepted(nested, "geo-rollback", "old-old", ["geoip", "module"], 6)

    def test_module_rollback(self):
        self.accepted(nested, "module-rollback", "new-old", ["module"], 7)

    def test_module_forward_audit_only(self):
        self.accepted(nested, "module-forward", "new-new", [], 7)

    def test_unreceipted_geo_is_already_published(self):
        self.accepted(boundary, "missing-receipt", "new-old", ["module"], 5)

    def test_boundary_emergency(self):
        self.accepted(boundary, "emergency", "new-old", ["module"], 6)

    def test_abandoned_admission_same_epoch(self):
        self.accepted(boundary, "admission-scratch", "old-old", ["geoip", "module"], 4)

    def test_torn_next_receipt(self):
        self.accepted(boundary, "torn-receipt", "new-old", ["module"], 5)

    def test_proposal_mutation(self):
        locks, old, args, kwargs = self.disposed("module-forward")
        with locks.lock("prepare"):
            plan = fresh.plan(locks, *args, **kwargs)
            with self.assertRaises(StalePreparation):
                fresh.validate_plan(locks, {**plan, "operations": ["module"]}, *args, **kwargs)
            with self.assertRaises(StalePreparation):
                fresh.validate_plan(locks, old, *args, **kwargs)

    def test_new_fence_with_unchanged_files(self):
        locks, _, args, kwargs = self.disposed()
        with locks.lock("prepare"):
            with locks.lock("publication"):
                locks.fence()
            with self.assertRaises(StalePreparation):
                fresh.plan(locks, *args, **kwargs)

    def test_emergency_fence_during_provenance(self):
        locks, _, args, kwargs = self.disposed()
        verify = e.verify_provenance

        def fence_after(*a, **k):
            verify(*a, **k)
            with locks.lock("publication"):
                locks.fence()

        with locks.lock("prepare"), patch.object(e, "verify_provenance", side_effect=fence_after):
            with self.assertRaisesRegex(StalePreparation, "changed during"):
                fresh.plan(locks, *args, **kwargs)

    def test_preparation_lock_required(self):
        locks, _, args, kwargs = self.disposed()
        with self.assertRaisesRegex(ValueError, "lock not held"):
            fresh.plan(locks, *args, **kwargs)

    def test_wrong_hash_selection(self):
        locks, _, args, kwargs = self.disposed()
        with locks.lock("prepare"):
            for name in ("receipt_sha256", "state_sha256", "archive_sha256"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    fresh.plan(locks, {**args[0], name: "0" * 64}, *args[1:], **kwargs)
            for index in (1, 3):
                with self.subTest(index=index), self.assertRaises(ValueError):
                    fresh.plan(locks, *args[:index], "0" * 64, *args[index + 1:], **kwargs)

    def test_rehashed_false_disposition(self):
        locks, _, args, kwargs = self.disposed()
        path = Path(args[0]["archive"])
        envelope = d.decode(path.read_bytes())
        payload = r._json_bytes({**envelope, "publication_authorized": True})
        path.write_bytes(payload)
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "verified endpoint"):
            fresh.plan(locks, {**args[0], "archive_sha256": d.digest(payload)}, *args[1:], **kwargs)

    def test_rehashed_scratch_active_mismatch(self):
        locks, _, args, kwargs = self.disposed("torn-receipt", boundary)
        path = Path(args[0]["archive"])
        envelope = d.decode(path.read_bytes())
        payload = r._json_bytes({**envelope, "active_hex": envelope["scratch_hex"]})
        path.write_bytes(payload)
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            fresh.plan(locks, {**args[0], "archive_sha256": d.digest(payload)}, *args[1:], **kwargs)

    def test_unresolved_scratch_or_lower_journal(self):
        locks, _, args, kwargs = self.disposed()
        root = locks.directory.parent / "geobase"
        with locks.lock("prepare"):
            for path in (locks.directory / e.INTENT, locks.directory / e.STAGE,
                         locks.directory / "disposed-outer-other.preparing",
                         root / fresh.life.journal.PENDING):
                path.write_bytes(b"untouched")
                with self.subTest(path=path), self.assertRaises(ValueError):
                    fresh.plan(locks, *args, **kwargs)
                self.assertEqual(path.read_bytes(), b"untouched")
                path.unlink()

    def test_input_drift(self):
        locks, _, args, kwargs = self.disposed()
        path = kwargs["builder"]
        path.chmod(0o600)
        path.write_bytes(b"different")
        with locks.lock("prepare"), self.assertRaises(ValueError):
            fresh.plan(locks, *args, **kwargs)

    def test_rehearsal_read_only_and_missing_locks(self):
        fixture = original.DispositionTests()
        self.addCleanup(fixture.doCleanups)
        config, _, _, report, parent = fixture.fresh()
        prior = parent / "pr65.json"
        prior.write_text(json.dumps(stale.rehearsal(config, report, parent)))
        source = parent / "pr66.json"
        source.write_text(json.dumps(planning.rehearsal(config, prior, d.digest(prior.read_bytes()), parent)))
        for runner, case in ((nested, "module-forward"), (boundary, "torn-receipt")):
            selected = runner.run(config, source, d.digest(source.read_bytes()), parent, case)
            path = parent / (case + ".json")
            path.write_text(json.dumps(selected))
            sha = d.digest(path.read_bytes())
            with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                rehearsal.rehearsal(config, path, "0" * 64, parent)
            with patch.object(Path, "mkdir", side_effect=AssertionError("No directory creation")):
                report = rehearsal.rehearsal(config, path, sha, parent)
            self.assertEqual(report["case"], case)
            self.assertTrue(report["repeat_identical"])
            self.assertTrue(report["workspace_unchanged"])
            self.assertFalse(report["current_upstream_verified"])
            self.assertFalse(report["publication_invoked"])
            lock = Path(selected["workspace"]) / "coordination/prepare.lock"
            lock.unlink()
            with self.assertRaises(FileNotFoundError):
                rehearsal.rehearsal(config, path, sha, parent)
            self.assertFalse(lock.exists())

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_post_disposition.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
