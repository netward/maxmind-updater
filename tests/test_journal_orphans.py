"""Real orphan phase kills, interrupted cleanup and fail-closed checks."""
import os
from pathlib import Path
import signal
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_journal_orphans as rehearsal
import test_durable_publication_journal as fixtures

journal = rehearsal.journal


class JournalOrphanTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DurableJournalTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_all_phase_boundaries(self):
        for point in rehearsal.POINTS:
            with self.subTest(point=point):
                f = fixtures.DurableJournalTests()
                f.setUp()
                try:
                    result = rehearsal.exercise(f.config, f.old, point)
                    self.assertTrue(result["journal_cleared"])
                    self.assertTrue(result["idempotent"])
                    self.assertEqual(result["sha256"], f.old if point in rehearsal.POST else f.active)
                finally:
                    f.doCleanups()

    def test_recovery_cleanup_can_be_killed_again(self):
        f = self.f
        before = fixtures.files(f.root)
        journal.kill_at(f.config, f.old, "preparing-ready")
        pid = os.fork()
        if pid == 0:
            def checkpoint(name):
                if name == "preparing-cleanup-partial":
                    os.kill(os.getpid(), signal.SIGKILL)
            journal.recover(f.config, checkpoint)
            os._exit(2)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        self.assertEqual(journal.recover(f.config)["action"], "discard-preparing")
        self.assertEqual(fixtures.files(f.root), before)

    def test_done_after_rollback(self):
        f = self.f
        before = fixtures.files(f.root)
        journal.kill_at(f.config, f.old, "version.json")
        pid = os.fork()
        if pid == 0:
            def checkpoint(name):
                if name == "done-renamed":
                    os.kill(os.getpid(), signal.SIGKILL)
            journal.recover(f.config, checkpoint)
            os._exit(2)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        self.assertEqual(journal.recover(f.config), {"action": "finish-cleanup", "sha256": f.active})
        self.assertEqual(fixtures.files(f.root), before)

    def test_conflicting_phases_rejected(self):
        f = self.f
        journal.kill_at(f.config, f.old, "intent")
        (f.root / journal.DONE).mkdir(mode=0o700)
        before = fixtures.files(f.root)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            journal.recover(f.config)
        self.assertEqual(fixtures.files(f.root), before)

    def test_inconsistent_flat_publication_rejected(self):
        f = self.f
        journal.kill_at(f.config, f.old, "preparing-ready")
        (f.root / "geoip.dat").write_bytes(b"corrupt")
        before = fixtures.files(f.root)
        with self.assertRaises(ValueError):
            journal.recover(f.config)
        self.assertEqual(fixtures.files(f.root), before)

    def test_unsafe_or_unknown_scratch_rejected(self):
        f = self.f
        journal.kill_at(f.config, f.old, "preparing-partial")
        stage = f.root / journal.PREPARING
        unexpected = stage / "operator-file"
        unexpected.write_bytes(b"keep")
        before = fixtures.files(f.root)
        with self.assertRaisesRegex(ValueError, "Unexpected orphan entry"):
            journal.recover(f.config)
        self.assertEqual(fixtures.files(f.root), before)
        unexpected.unlink()
        (stage / "new-1").symlink_to(f.root / "geoip.dat")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            journal.recover(f.config)

    def test_surviving_intent_checks_backup(self):
        f = self.f
        journal.kill_at(f.config, f.old, "done-renamed")
        (f.root / "geoip.dat.bak").write_bytes(b"corrupt")
        before = fixtures.files(f.root)
        with self.assertRaisesRegex(ValueError, "differs from intent"):
            journal.recover(f.config)
        self.assertEqual(fixtures.files(f.root), before)


if __name__ == "__main__":
    unittest.main()
