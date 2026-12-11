"""Planning must not acquire publication authority or modify evidence."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_stale_disposition as fixtures
import rehearse_stale_disposition as disposition_rehearsal
import rehearse_safe_replan as rehearsal
import safe_replan as planner
import integrated_disposition as d
import integrated_writer as writer
from split_publication_locks import StalePreparation

r = rehearsal.r


class SafeReplanTests(unittest.TestCase):
    def fresh(self, point="geo:hot-imported"):
        helper = fixtures.DispositionTests()
        self.addCleanup(helper.doCleanups)
        config, locks, sha, report, parent = helper.fresh(point)
        with locks.lock("prepare"):
            disposed = d.disposition(locks, sha, config)
        work = locks.directory.parent
        snap = work / "prepared-inputs"
        args = (sha, disposed["archive_sha256"], snap, config, snap / "module-sources")
        kwargs = {"builder": snap / "converter"}
        return locks, args, kwargs

    def accepted(self, point, endpoint, operations, generation):
        locks, args, kwargs = self.fresh(point)
        before = r.evidence_tools.snapshot_files(locks.directory.parent)
        with locks.lock("prepare"), patch.object(locks, "commit", side_effect=AssertionError("commit forbidden")):
            plan = planner.plan(locks, *args, **kwargs)
            self.assertEqual(planner.validate_plan(locks, plan, *args, **kwargs), plan)
        self.assertEqual(plan["endpoint"], endpoint)
        self.assertEqual(plan["operations"], operations)
        self.assertEqual(plan["token"]["generation"], generation)
        self.assertEqual(plan["expected_generation"], generation + len(operations))
        self.assertFalse(plan["publication_authorized"])
        self.assertFalse(plan["promotion_authorized"])
        self.assertEqual(r.evidence_tools.snapshot_files(locks.directory.parent), before)

    def test_old_old_two_operations(self):
        self.accepted("geo:hot-imported", "old-old", ["geoip", "module"], 4)

    def test_new_old_one_operation(self):
        self.accepted("module:module.txt", "new-old", ["module"], 5)

    def test_new_new_audit_only(self):
        self.accepted("module:module-latest.json", "new-new", [], 5)

    def test_generation_invalidates_proposal(self):
        locks, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            plan = planner.plan(locks, *args, **kwargs)
            with locks.lock("publication"):
                locks.fence()
            with self.assertRaises(StalePreparation):
                planner.validate_plan(locks, plan, *args, **kwargs)
            with self.assertRaises(StalePreparation):
                planner.plan(locks, *args, **kwargs)

    def test_fence_during_planning(self):
        locks, args, kwargs = self.fresh()
        verify = planner.verify_inputs
        def fence_after(*a, **k):
            verify(*a, **k)
            with locks.lock("publication"):
                locks.fence()
        with locks.lock("prepare"), patch.object(planner, "verify_inputs", side_effect=fence_after):
            with self.assertRaises(StalePreparation):
                planner.plan(locks, *args, **kwargs)

    def test_proposal_tamper(self):
        locks, args, kwargs = self.fresh()
        with locks.lock("prepare"):
            plan = planner.plan(locks, *args, **kwargs)
            plan["operations"] = ["module"]
            with self.assertRaises(StalePreparation):
                planner.validate_plan(locks, plan, *args, **kwargs)

    def test_archive_hash_mismatch(self):
        locks, args, kwargs = self.fresh()
        path = d.archive_path(locks, args[0])
        path.write_bytes(b"{}")
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            planner.plan(locks, *args, **kwargs)

    def test_rehashed_false_endpoint_rejected(self):
        locks, args, kwargs = self.fresh()
        path = d.archive_path(locks, args[0])
        record = d.decode(path.read_bytes())
        record["endpoint"] = "new-new"
        path.write_bytes(r._json_bytes(record))
        args = (args[0], d.digest(path.read_bytes()), *args[2:])
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "classification mismatch"):
            planner.plan(locks, *args, **kwargs)

    def test_unresolved_intent(self):
        locks, args, kwargs = self.fresh()
        (locks.directory / writer.STAGE).write_bytes(b"partial")
        with locks.lock("prepare"), self.assertRaisesRegex(ValueError, "Unresolved"):
            planner.plan(locks, *args, **kwargs)

    def test_modified_geoip_seal(self):
        locks, args, kwargs = self.fresh()
        path = locks.directory.parent / "prepared-release/hot/geoip.dat"
        path.chmod(0o600)
        path.write_bytes(b"tampered")
        with locks.lock("prepare"), self.assertRaises(ValueError):
            planner.plan(locks, *args, **kwargs)

    def test_modified_module_seal(self):
        locks, args, kwargs = self.fresh()
        path = locks.directory.parent / "prepared-module/module.txt"
        path.chmod(0o600)
        path.write_bytes(b"tampered")
        with locks.lock("prepare"), self.assertRaises(ValueError):
            planner.plan(locks, *args, **kwargs)

    def test_changed_selected_geoip_inputs_require_fresh_preparation(self):
        locks, args, kwargs = self.fresh()
        with tempfile.TemporaryDirectory() as tmp:
            converter = Path(tmp) / "converter"
            converter.write_bytes(kwargs["builder"].read_bytes() + b"changed")
            with locks.lock("prepare"), self.assertRaises(planner.FreshPreparationRequired):
                planner.plan(locks, *args, builder=converter)

    def test_changed_selected_module_inputs_require_fresh_preparation(self):
        locks, args, kwargs = self.fresh()
        with tempfile.TemporaryDirectory() as tmp:
            sources = Path(tmp) / "sources"
            shutil.copytree(args[-1], sources)
            path = sources / "delegated-ripencc"
            path.chmod(0o600)
            path.write_bytes(path.read_bytes() + b"changed")
            checksum = sources / "delegated-ripencc.checksum"
            checksum.chmod(0o600)
            checksum.write_text(hashlib.md5(path.read_bytes()).hexdigest() + "\n")
            with locks.lock("prepare"), self.assertRaises(planner.FreshPreparationRequired):
                planner.plan(locks, *args[:-1], sources, **kwargs)

    def test_host_rehearsal_clones_disposition(self):
        helper = fixtures.DispositionTests()
        self.addCleanup(helper.doCleanups)
        config, locks, sha, report, parent = helper.fresh()
        disposed = disposition_rehearsal.rehearsal(config, report, parent)
        path = parent / "pr65.json"
        path.write_text(json.dumps(disposed))
        result = rehearsal.rehearsal(config, path, d.digest(path.read_bytes()), parent)
        self.assertEqual(result["proposal"]["operations"], ["geoip", "module"])
        self.assertTrue(result["workspace_unchanged"])
        self.assertTrue(result["repeat_identical"])
        self.assertFalse(result["current_upstream_verified"])

    def test_standalone_cli(self):
        script = Path(__file__).resolve().parents[1] / "scripts/rehearse_safe_replan.py"
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, "-E", "-s", "-B", str(script), "--help"],
                                  cwd=cwd, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--report-sha256", proc.stdout)
