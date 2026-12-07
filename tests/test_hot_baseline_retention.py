"""Hot baseline protection is opt-in and tested only in isolated copies."""
import os
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_publication_mode as mode
import test_independent_baseline as fixtures

HOUR = 3600 * 10**9


class HotBaselineRetentionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.BaselineStoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.config = self.fixture.config
        self.root = self.fixture.root
        self.store = self.fixture.store
        self.other = self.fixture.fixture.old
        self.active = self.fixture.fixture.active
        self.pin = mode.baseline.pin_active(self.config, self.store)
        mode.journal.switch(self.config, self.other)
        self.config["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        self.now = max((self.root / "releases" / d).stat().st_mtime_ns
                       for d in (self.active, self.other)) + HOUR
        os.utime(self.root / "releases" / self.other, ns=(self.now, self.now))

    def run_retention(self, hours=0, **kwargs):
        return mode.retention.run(self.config, now_ns=self.now + hours * HOUR, **kwargs)

    def test_hot_pin_survives_grace_and_fallback(self):
        self.assertEqual(self.run_retention(protect_baseline=True), 0)
        self.assertEqual(self.run_retention(49, protect_baseline=True), 0)
        self.assertEqual(mode.hashes(self.root / "releases" / self.active), self.pin["files"])
        fixture = {"sha256": self.other, "files": mode.hashes(self.root / "releases" / self.other)}
        self.assertEqual(mode.apply(self.config, self.store, fixture, "auto")["to"], self.active)

    def test_opt_in_clears_previous_deletion_eligibility(self):
        self.assertEqual(self.run_retention(), 0)
        self.assertEqual(self.run_retention(49, protect_baseline=True), 0)
        self.assertEqual(self.run_retention(50), 0)
        self.assertEqual(self.run_retention(97), 0)
        self.assertEqual(self.run_retention(98), 1)
        self.assertFalse((self.root / "releases" / self.active).exists())

    def test_dry_run_does_not_change_state(self):
        before = fixtures.fixture.files(self.root.parent)
        self.assertEqual(self.run_retention(49, protect_baseline=True, dry_run=True), 0)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_missing_pin_rejects_before_deletion(self):
        (self.store / "baseline-pin.json").unlink()
        before = fixtures.fixture.files(self.root.parent)
        with self.assertRaises((ValueError, OSError)):
            self.run_retention(49, protect_baseline=True)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_corrupt_cold_and_hot_copy_rejected(self):
        for parent in (self.store, self.root):
            path = parent / "releases" / self.active / "report.json"
            original = path.read_bytes()
            path.write_bytes(b"bad")
            before = fixtures.fixture.files(self.root.parent)
            with self.assertRaisesRegex(ValueError, "Baseline integrity mismatch"):
                self.run_retention(49, protect_baseline=True)
            self.assertEqual(fixtures.fixture.files(self.root.parent), before)
            path.write_bytes(original)

    def test_missing_hot_release_rejected(self):
        shutil.rmtree(self.root / "releases" / self.active)
        before = fixtures.fixture.files(self.root.parent)
        with self.assertRaisesRegex(ValueError, "Missing or incomplete baseline"):
            self.run_retention(49, protect_baseline=True)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_pending_journal_rejected(self):
        (self.root / ".publication-txn").mkdir()
        before = fixtures.fixture.files(self.root.parent)
        with self.assertRaisesRegex(ValueError, "Unresolved publication journal"):
            self.run_retention(49, protect_baseline=True)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_complete_rehearsal_preserves_live_fixture(self):
        # The rehearsal starts with the currently published known MaxMind fixture.
        before = fixtures.fixture.files(self.root)
        result = mode.rehearsal(self.config, self.root.parent, self.active, protect_baseline=True)
        self.assertEqual(result["scope"], "isolated-hot-baseline-retention")
        self.assertTrue(result["controller"]["retention"]["hot_baseline_preserved"])
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(fixtures.fixture.files(self.root), before)


if __name__ == "__main__":
    unittest.main()
