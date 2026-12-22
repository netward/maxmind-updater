"""Private, disposable migrated stores. No host paths, timers or installed data."""
from contextlib import redirect_stdout
import fcntl
import io
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import test_publication_writer as fixtures
import publication_maintenance as maintenance
import publication_migration as migration
import publication_writer as writer
import release_leases
import release_retention as retention


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        f = self.f = fixtures.WriterTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.config["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        f.config["disk_guard"] = {"enabled": True, "min_free_mb": 0, "min_free_percent": 0}
        f.destination = f.base / "maintenance"
        f.pin = migration.plan_sha256(migration.plan(f.config, f.destination))
        migration.apply(f.config, f.destination, f.pin)
        self.hot = f.destination / "geobase"
        self.coord = f.destination / "coordination"
        self.state = self.hot / retention.STATE_NAME
        f.octet = 9
        self.pair = f.write()
        self.first = time.time_ns()
        self.due = self.first + 48 * 3600 * 10**9

    def review(self, now=None, **options):
        with patch.object(maintenance.time, "time_ns", return_value=now or self.first) as clock:
            result = maintenance.run(self.f.config, self.f.destination, self.f.pin,
                                     export=self.f.edge, **options)
        clock.assert_called_once_with()
        return result

    def age(self):
        preview = self.review(max_remove=0)
        first = self.review(max_remove=0, apply=preview["maintenance_sha256"])
        self.assertTrue(first["applied"])
        self.assertEqual(first["removed"], 0)
        self.assertEqual(len(retention.read_state(self.state)), 2)
        return self.review(self.due)

    @staticmethod
    def snapshot(root):
        return {str(p.relative_to(root)): (p.lstat().st_ino, p.lstat().st_mtime_ns,
                                         p.read_bytes() if p.is_file() else None)
                for p in root.rglob("*")}

    def test_preview_stable_read_only_and_exact_approval(self):
        before = self.snapshot(self.f.base)
        report = self.review()
        self.assertEqual(report, self.review(self.due))
        self.assertEqual(report["generation"], self.pair["generation"])
        self.assertFalse(report["applied"] or report["promotion_authorized"])
        self.assertEqual(len(report["plan"]["observing"]), 2)
        self.assertFalse(self.state.exists())
        for options in ({"apply": self.f.pin}, {"apply": True}, {"apply": "abc"},
                        {"max_remove": -1}, {"max_remove": False},
                        {"max_remove": 3, "apply": report["maintenance_sha256"]}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.review(**options)
        self.assertEqual(before, self.snapshot(self.f.base))

    def test_apply_removes_only_due_hot_releases_and_rejects_replay(self):
        baseline = self.snapshot(self.f.destination / "baseline-store")
        export = self.snapshot(self.f.edge)
        plan = self.age()
        self.assertEqual(len(plan["plan"]["deletions"]), 2)
        self.assertEqual(plan["plan"]["protected"], {
            "releases": [self.pair["geoip_sha256"]], "module-releases": [self.pair["module_sha256"]]})
        before = self.snapshot(self.f.base)
        with self.assertRaisesRegex(ValueError, "exceed limit"):
            self.review(self.due, max_remove=1, apply=plan["maintenance_sha256"])
        self.assertEqual(before, self.snapshot(self.f.base))
        result = self.review(self.due + 10, apply=plan["maintenance_sha256"])
        self.assertEqual(result["removed"], 2)
        self.assertEqual(result["generation"], self.pair["generation"] + 2)
        for key in plan["plan"]["deletions"]:
            self.assertFalse((self.hot / key).exists())
        self.assertEqual(self.f.original, self.f.snapshot())
        self.assertEqual(self.snapshot(self.f.destination / "baseline-store"), baseline)
        self.assertEqual(self.snapshot(self.f.edge), export)
        self.assertFalse(retention.deletion_pending(self.hot))
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.review(self.due + 11, apply=plan["maintenance_sha256"])

    def test_crossing_grace_between_review_and_apply_stops_before_fence(self):
        self.age()
        early = self.review(self.due - 1)
        self.assertFalse(early["plan"]["deletions"])
        before = self.snapshot(self.f.base)
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.review(self.due, apply=early["maintenance_sha256"])
        self.assertEqual(before, self.snapshot(self.f.base))

    def test_corrupt_second_store_cannot_cause_partial_batch(self):
        report = self.age()
        key = next(k for k in report["plan"]["deletions"] if k.startswith("module-releases/"))
        module = self.hot / key / "module.txt"
        module.write_bytes(b"X" * module.stat().st_size)
        before = self.snapshot(self.f.base)
        with self.assertRaisesRegex(ValueError, "release bytes"):
            self.review(self.due, apply=report["maintenance_sha256"])
        self.assertEqual(before, self.snapshot(self.f.base))

    def test_missing_stale_and_foreign_exports(self):
        old = self.f.edge
        self.f.edge = self.f.base / "missing"
        with self.assertRaisesRegex(ValueError, "stale HTTP"):
            self.review()
        self.f.edge = old
        # An intact earlier export is insufficient after a private change.
        target = (old / "current").readlink()
        self.f.octet = 10
        self.f.fixture.converter.write_bytes(b"new test converter")
        self.f.write()
        (old / "current").unlink()
        (old / "current").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "stale HTTP"):
            self.review()
        self.f.destination = self.f.base / "other"
        self.f.pin = migration.plan_sha256(migration.plan(self.f.config, self.f.destination))
        migration.apply(self.f.config, self.f.destination, self.f.pin)
        with self.assertRaisesRegex(ValueError, "enrollment mismatch"):
            self.review()

    def test_lease_changes_selection_and_blocks_stale_plan(self):
        report = self.age()
        name = next(k for k in report["plan"]["deletions"] if k.startswith("releases/"))
        digest = name.split("/")[1]
        locks = writer.Coordinator(self.f.config, self.f.destination, self.f.pin)
        with locks.lock("prepare"):
            locks.commit(locks.capture(), lambda: release_leases.acquire(
                self.hot, "protect", "releases", digest))
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.review(self.due, apply=report["maintenance_sha256"])
        fresh = self.review(self.due)
        self.assertIn(digest, fresh["plan"]["protected"]["releases"])
        result = self.review(self.due, apply=fresh["maintenance_sha256"])
        self.assertEqual(result["removed"], 1)
        self.assertTrue((self.hot / name / "geoip.dat").is_file())

    def test_scratch_retirement_and_unknown_entries_block_writes(self):
        plan = self.age()
        for path in (self.hot / "releases" / "unknown", self.hot / retention.PREP,
                     self.coord / ".integrated-cycle.json", self.coord / migration.RETIRED):
            path.touch()
            before = self.snapshot(self.f.base)
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.review(self.due, apply=plan["maintenance_sha256"])
            self.assertEqual(before, self.snapshot(self.f.base))
            path.unlink()

    def test_disk_reserve_blocks_before_any_mutation(self):
        report = self.age()
        before = self.snapshot(self.f.base)
        with patch.object(maintenance.disk_guard, "filesystem", return_value=(1, self.hot, 100, 1)):
            with self.assertRaises(maintenance.disk_guard.DiskSpaceError):
                self.review(self.due, apply=report["maintenance_sha256"])
        self.assertEqual(before, self.snapshot(self.f.base))

    def test_cli_default_and_global_lock(self):
        config = self.f.base / "config.yaml"
        config.write_text(json.dumps(self.f.config))
        lock = self.f.base / "updater.lock"
        lock.touch(mode=0o600)
        argv = ["maintenance", "--config", str(config), "--destination", str(self.f.destination),
                "--plan-sha256", self.f.pin, "--export", str(self.f.edge)]
        output = io.StringIO()
        with patch.object(writer, "LEGACY_LOCK", lock), patch.object(sys, "argv", argv), \
                patch.object(maintenance.os, "umask"), redirect_stdout(output):
            with lock.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    maintenance.main()
            maintenance.main()
        self.assertFalse(json.loads(output.getvalue())["applied"])
        self.assertFalse(self.state.exists())

    def test_interrupted_quarantine_needs_recovery_and_fresh_plan(self):
        report = self.age()
        with patch.object(retention, "finish_delete", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.review(self.due, apply=report["maintenance_sha256"])
        self.assertTrue(retention.deletion_pending(self.hot))
        interrupted = self.snapshot(self.f.base)
        with self.assertRaisesRegex(ValueError, "Unresolved retention"):
            self.review(self.due)
        self.assertEqual(self.snapshot(self.f.base), interrupted)
        self.f.recover()
        self.assertFalse(retention.deletion_pending(self.hot))
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.review(self.due, apply=report["maintenance_sha256"])
        self.assertEqual(len(self.review(self.due)["plan"]["deletions"]), 1)

    def test_timer_example_reviews_only_with_three_writable_lock_files(self):
        examples = ROOT / "deploy/examples"
        service = (examples / "mmu-publication-review.service").read_text()
        timer = (examples / "mmu-publication-review.timer").read_text()
        self.assertNotIn("--apply", service)
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn("PrivateNetwork=yes", service)
        writable = [line.partition("=")[2].split() for line in service.splitlines()
                    if line.startswith("ReadWritePaths=")]
        self.assertEqual(writable, [[str(writer.LEGACY_LOCK),
                                     "/var/lib/mmu-publication/coordination/prepare.lock",
                                     "/var/lib/mmu-publication/coordination/publication.lock"]])
        self.assertIn("Unit=mmu-publication-review.service", timer)
        self.assertNotIn("mmu-publication-review", (ROOT / "deploy/install-server.sh").read_text())
