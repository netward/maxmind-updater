"""Split lock protocol tests; actual fork and flock, synthetic GeoIP releases."""
import multiprocessing
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import test_pin_rotation as fixtures
import rehearse_split_locks as rehearsal
from split_publication_locks import SplitLocks, StalePreparation, LockTimeout


class SplitLockTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        return f

    def test_real_concurrent_preparation_fallback_and_replan(self):
        f = self.fresh()
        result = rehearsal.exercise(f.config, f.store, f.surrogate,
                                    f.source_config, f.workspace, f.new)
        self.assertTrue(result["stale_commit_rejected"])
        self.assertTrue(result["fallback_while_prepare_held"])
        self.assertEqual(result["replanned_commit"]["generation"], 2)

    def test_noop_emergency_fences_stale_token(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        locks.emergency(f.surrogate)
        with locks.lock("prepare"):
            token = locks.capture()
            other = SplitLocks(f.config, f.store)
            result = other.emergency(f.surrogate)
            self.assertFalse(result["fallback"]["decision"]["changed"])
            with self.assertRaises(StalePreparation):
                locks.commit(token, lambda: self.fail("stale callback"))

    def test_failed_writer_still_fences(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        with locks.lock("prepare"):
            token = locks.capture()
            def fail():
                raise RuntimeError("injected failure")
            with self.assertRaisesRegex(RuntimeError, "injected"):
                locks.commit(token, fail)
            with self.assertRaises(StalePreparation):
                locks.commit(token, lambda: self.fail("stale callback"))
            self.assertEqual(locks.capture()["generation"], 1)

    def test_lock_order_and_generation_guard(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        with self.assertRaises(ValueError):
            locks.capture()
        with locks.lock("publication"):
            with self.assertRaisesRegex(ValueError, "Missing generation"):
                locks.read_generation()
            with self.assertRaisesRegex(ValueError, "Lock order"):
                with locks.lock("prepare"):
                    pass
        locks.initialize()
        with locks.lock("publication"):
            self.assertEqual(locks.read_generation(), 0)

    def test_unsafe_lock_symlink_rejected(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        target = locks.directory / "elsewhere"
        target.write_text("unchanged")
        (locks.directory / "prepare.lock").symlink_to(target)
        with self.assertRaises(OSError):
            with locks.lock("prepare"):
                pass
        self.assertEqual(target.read_text(), "unchanged")

    def test_publication_lock_timeout_and_release_after_kill(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        ctx = multiprocessing.get_context("fork")
        parent, child = ctx.Pipe()
        def hold():
            parent.close()
            with SplitLocks(f.config, f.store).lock("publication"):
                child.send("held")
                child.recv()
        proc = ctx.Process(target=hold)
        proc.start()
        child.close()
        try:
            self.assertTrue(parent.poll(10))
            self.assertEqual(parent.recv(), "held")
            with self.assertRaises(LockTimeout):
                locks.emergency(f.surrogate, timeout=0.05)
        finally:
            proc.kill()
            proc.join(10)
            parent.close()
        self.assertFalse(proc.is_alive())
        self.assertEqual(locks.emergency(f.surrogate)["generation"], 1)
