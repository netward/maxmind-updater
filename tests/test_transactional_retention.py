"""Transactional retention with actual child SIGKILL, private test stores."""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_retention_crash as crash
import test_pin_rotation as fixtures

r = crash.retention


class TransactionalRetentionTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.rotate()
        return f

    def prepare(self):
        f = self.fresh()
        old = f.pin["sha256"]
        f.config["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        now = max(p.stat().st_mtime_ns for p in (f.root / "releases").iterdir()) + crash.HOUR
        os.utime(f.root / "releases" / f.other, ns=(now, now))
        r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        return f, old, now + 49 * crash.HOUR

    def test_all_checkpoints(self):
        for point in crash.POINTS:
            with self.subTest(point=point):
                f = self.fresh()
                result = crash.exercise(f.config, f.store, f.surrogate, f.pin["sha256"], point)
                self.assertTrue(result["obsolete_hot_removed"])
                self.assertTrue(result["idempotent"])
                self.assertEqual(result["fallback"]["to"], f.new)

    def test_unknown_quarantine_fails_closed(self):
        f, old, now = self.prepare()
        path = f.root / "releases" / (r.TRASH + old)
        path.mkdir()
        with self.assertRaisesRegex(ValueError, "without intent"):
            r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        self.assertTrue(path.exists())
        self.assertTrue((f.root / "releases" / old).exists())

    def test_corrupt_remaining_quarantine_rejected(self):
        f, old, now = self.prepare()
        crash.kill_at(f.config, now, "quarantined")
        trash = f.root / "releases" / (r.TRASH + old)
        (trash / "geoip.dat").write_bytes(b"bad")
        before = fixtures.fixtures.fixture.files(f.root.parent)
        with self.assertRaisesRegex(ValueError, "file hash mismatch"):
            r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)

    def test_dry_run_and_legacy_refuse_pending_deletion(self):
        f, old, now = self.prepare()
        crash.kill_at(f.config, now, "intent-committed")
        before = fixtures.fixtures.fixture.files(f.root.parent)
        for kwargs in ({"transactional": True, "dry_run": True}, {}):
            with self.assertRaisesRegex(ValueError, "Unresolved retention deletion"):
                r.run(f.config, now_ns=now, protect_baseline=True, **kwargs)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)

    def test_precommit_intent_rechecks_policy(self):
        f, old, now = self.prepare()
        crash.kill_at(f.config, now, "intent-committed")
        f.config["retention"]["keep_last"] = 3
        self.assertEqual(r.run(f.config, now_ns=now, transactional=True, protect_baseline=True), 0)
        self.assertTrue((f.root / "releases" / old).exists())
        r.assert_no_deletion(f.root)

    def test_module_deletion_recovers(self):
        from generate_module import publish_module
        f = self.fresh()
        old = crash.rb.output_snapshot(f.config, "module")["module.txt"]
        publish_module(b"#!name=New\n[Rule]\n", f.root)
        new = crash.rb.output_snapshot(f.config, "module")["module.txt"]
        f.config["retention"] = {"enabled": True, "keep_last": 3, "min_age_hours": 48}
        # Keep the three GeoIP releases, then make four module releases.
        for i in range(2):
            publish_module(f"#!name=New{i}\n[Rule]\n".encode(), f.root)
        now = max(p.stat().st_mtime_ns for p in (f.root / "module-releases").iterdir()) + crash.HOUR
        os.utime(f.root / "module-releases" / old, ns=(now-100*crash.HOUR, now-100*crash.HOUR))
        before = crash.rb.output_snapshot(f.config, "module")
        r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        crash.kill_at(f.config, now + 49*crash.HOUR, "delete-partial")
        self.assertEqual(r.run(f.config, now_ns=now+49*crash.HOUR, transactional=True, protect_baseline=True), 1)
        self.assertEqual(crash.rb.output_snapshot(f.config, "module"), before)
        self.assertTrue((f.root / "module-releases" / new).exists())
        r.assert_no_deletion(f.root)

    def test_requires_protection_and_rejects_journal(self):
        f, old, now = self.prepare()
        with self.assertRaisesRegex(ValueError, "requires protected baseline"):
            r.run(f.config, transactional=True)
        (f.root / ".publication-txn").mkdir()
        with self.assertRaisesRegex(ValueError, "Unresolved publication journal"):
            r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        self.assertTrue((f.root / "releases" / old).exists())


if __name__ == "__main__":
    unittest.main()
