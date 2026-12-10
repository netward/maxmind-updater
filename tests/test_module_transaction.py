"""Real module writer death, fail-closed validation and repeated recovery."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_module_transaction as rehearsal
import test_pin_rotation as fixtures
from publication_authority import authorized, module_pending
from split_publication_locks import SplitLocks

module = rehearsal.module


class ModuleTransactionTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        rehearsal.life.mode.apply(f.config, f.store, f.surrogate, "maxmind")
        return f

    def test_all_module_boundaries(self):
        for point in rehearsal.POINTS:
            with self.subTest(point=point):
                f = self.fresh()
                result = rehearsal.exercise(f.config, f.store, f.surrogate,
                                             f.source_config, f.workspace, f.new, point)
                self.assertEqual(result["active_module"], result["new"])
                self.assertTrue(result["module_clear"])
                self.assertEqual(result["retry"] is None, point in rehearsal.POST)

    def test_corrupt_pending_release_fails_closed(self):
        f = self.fresh()
        locks = rehearsal.setup(f.config, f.store)
        rehearsal.kill_publish(locks, b"synthetic module\n", "module.txt")
        record = rehearsal.life.retention.read_json(f.root / module.INTENT)
        (f.root / "module-releases" / record["new"] / "module.txt").write_bytes(b"corrupt")
        before = module.flat(f.root)
        with self.assertRaisesRegex(ValueError, "Invalid immutable module bytes"):
            locks.emergency(f.surrogate)
        self.assertEqual(module.flat(f.root), before)
        self.assertTrue(module_pending(f.root))

    def test_recovery_itself_killed_then_retry(self):
        f = self.fresh()
        locks = rehearsal.setup(f.config, f.store)
        old = module.coherent(locks, f.root)
        rehearsal.kill_publish(locks, b"synthetic module\n", "module.txt")
        def recover(checkpoint):
            child = SplitLocks(f.config, f.store)
            with child.lock("publication"):
                generation = child.fence()
                with authorized(child, f.root, generation):
                    module.recover(child, checkpoint=checkpoint)
        rehearsal.crash.kill(recover, "module.txt")
        self.assertTrue(module_pending(f.root))
        result = locks.emergency(f.surrogate)
        self.assertEqual(result["module_recovery"]["action"], "rollback")
        self.assertEqual(module.coherent(locks, f.root), old)
        self.assertFalse(module_pending(f.root))

    def test_bare_lock_and_unenrolled_writer_denied(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        with locks.lock("prepare"), locks.lock("publication"):
            with self.assertRaisesRegex(ValueError, "enrolled root"):
                module.publish(locks, b"new")
        locks.enable_authority()
        with locks.lock("prepare"), locks.lock("publication"):
            with self.assertRaisesRegex(ValueError, "authority required"):
                module.publish(locks, b"new")
