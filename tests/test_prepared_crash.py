"""Real SIGKILL and prepared import recovery on synthetic releases."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_prepared_crash as crash
import test_pin_rotation as fixtures
from split_publication_locks import SplitLocks


class PreparedCrashTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        crash.mode.apply(f.config, f.store, f.surrogate, "maxmind")
        return f

    def test_all_import_boundaries(self):
        for point in crash.POINTS:
            with self.subTest(point=point):
                f = self.fresh()
                result = crash.exercise(f.config, f.store, f.surrogate, f.source_config,
                                        f.workspace, f.new, point)
                self.assertEqual(result["active"], f.new)
                self.assertTrue(result["lease_clear"])
                self.assertEqual(result["retry"] is None, point in crash.POST)

    def killed_hot(self, f):
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        with locks.lock("prepare"):
            token = locks.capture()
            seal = crash.prepared.seal_release(locks, token, f.source_config, f.workspace, f.new)
        def publish(cp):
            child = SplitLocks(f.config, f.store)
            with child.lock("prepare"):
                child.commit(token, lambda: crash.prepared.publish_sealed(
                    child, token, seal, f.source_config, f.workspace, checkpoint=cp))
        crash.kill(publish, "hot-imported")
        return locks

    def test_corrupt_pending_copy_fails_closed(self):
        f = self.fresh()
        locks = self.killed_hot(f)
        path = f.root.parent / "prepared-release/cold/report.json"
        path.chmod(0o600)
        path.write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "Prepared copy changed"):
            locks.emergency(f.surrogate)
        self.assertTrue(crash.prepared.pending(locks))
        self.assertTrue((f.root / "releases" / f.new).exists())
        self.assertEqual(crash.rb.output_snapshot(f.config, "geoip")["geoip.dat"], f.pin["sha256"])

    def test_recovery_killed_after_rollback_rename(self):
        f = self.fresh()
        locks = self.killed_hot(f)
        def recover(cp):
            child = SplitLocks(f.config, f.store)
            with child.lock("publication"):
                child.fence()
                crash.prepared.recover(child, checkpoint=cp)
        crash.kill(recover, "rollback-hot")
        self.assertTrue(crash.prepared.pending(locks))
        self.assertFalse((f.root / "releases" / f.new).exists())
        result = locks.emergency(f.surrogate)
        self.assertEqual(result["prepared_recovery"]["action"], "rollback")
        self.assertFalse(crash.prepared.pending(locks))
