"""Independent baseline store and real isolated retention tests."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_baseline_store as baseline
import test_durable_publication_journal as fixture


class BaselineStoreTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.DurableJournalTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.config = self.fixture.config
        self.root = self.fixture.root
        self.store = self.root.parent / "baseline-store"
        self.store.mkdir(mode=0o700)
        (self.store / "releases").mkdir(mode=0o700)

    def test_pin_and_idempotent_pin_preserve_public(self):
        before = fixture.files(self.root)
        pin = baseline.pin_active(self.config, self.store)
        self.assertEqual(pin["sha256"], self.fixture.active)
        self.assertEqual(baseline.inspect(self.config, self.store), pin)
        saved = fixture.files(self.store)
        self.assertEqual(baseline.pin_active(self.config, self.store), pin)
        self.assertEqual(fixture.files(self.store), saved)
        self.assertEqual(fixture.files(self.root), before)

    def test_pin_update_keeps_old_release_and_active_unchanged(self):
        first = baseline.pin_active(self.config, self.store)
        baseline.journal.switch(self.config, self.fixture.old)
        before = fixture.files(self.root)
        second = baseline.pin_active(self.config, self.store)
        self.assertEqual(second["sha256"], self.fixture.old)
        self.assertTrue((self.store / "releases" / first["sha256"]).is_dir())
        self.assertEqual(fixture.files(self.root), before)

    def test_corrupt_pinned_report_rejects_restore(self):
        pin = baseline.pin_active(self.config, self.store)
        (self.store / "releases" / pin["sha256"] / "report.json").write_bytes(b"bad")
        before = fixture.files(self.root)
        with self.assertRaisesRegex(ValueError, "Baseline file hash mismatch"):
            baseline.restore_release(self.config, self.store)
        self.assertEqual(fixture.files(self.root), before)

    def test_pin_write_failure_keeps_previous_pin(self):
        first = baseline.pin_active(self.config, self.store)
        baseline.journal.switch(self.config, self.fixture.old)
        with patch.object(baseline, "_atomic_write", side_effect=OSError("injected")):
            with self.assertRaisesRegex(OSError, "injected"):
                baseline.pin_active(self.config, self.store)
        self.assertEqual(baseline.inspect(self.config, self.store), first)

    def test_existing_destination_mismatch_rejected(self):
        pin = baseline.pin_active(self.config, self.store)
        (self.root / "releases" / pin["sha256"] / "report.json").write_bytes(b"bad")
        before = fixture.files(self.root)
        with self.assertRaisesRegex(ValueError, "differs from pinned"):
            baseline.restore_release(self.config, self.store)
        self.assertEqual(fixture.files(self.root), before)

    def test_pending_transaction_blocks_pin_and_import(self):
        baseline.pin_active(self.config, self.store)
        baseline.journal.kill_at(self.config, self.fixture.old, "intent")
        before = fixture.files(self.root)
        with self.assertRaisesRegex(ValueError, "Pending"):
            baseline.pin_active(self.config, self.store)
        with self.assertRaisesRegex(ValueError, "Pending"):
            baseline.restore_release(self.config, self.store)
        self.assertEqual(fixture.files(self.root), before)

    def test_real_retention_removes_copy_then_restore(self):
        before = fixture.files(self.root)
        result = baseline.rehearsal(self.config, self.root.parent, self.fixture.old)
        self.assertEqual(result["scope"], "isolated-baseline-retention")
        self.assertTrue(result["baseline"]["isolated_release_removed"])
        self.assertTrue(result["baseline"]["baseline_survived"])
        self.assertTrue(result["baseline"]["baseline_restored"])
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(fixture.files(self.root), before)


if __name__ == "__main__":
    unittest.main()
