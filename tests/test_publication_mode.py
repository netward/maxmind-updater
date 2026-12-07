"""Mode policy tests use historical MaxMind surrogates, never provider data."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_publication_mode as mode
import test_independent_baseline as fixture


class ModeControllerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.BaselineStoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.config = self.fixture.config
        self.root = self.fixture.root
        self.store = self.fixture.store
        self.active = self.fixture.fixture.active
        self.other = self.fixture.fixture.old
        self.pin = mode.baseline.pin_active(self.config, self.store)
        self.surrogate = {"sha256": self.other,
                          "files": mode.hashes(self.root / "releases" / self.other)}

    def files(self):
        return fixture.fixture.files(self.root.parent)

    def plan(self, requested="maxmind", **kwargs):
        return mode.plan(self.config, self.store, self.surrogate, requested, **kwargs)

    def apply(self, requested="maxmind", **kwargs):
        return mode.apply(self.config, self.store, self.surrogate, requested, **kwargs)

    def test_default_and_explicit_maxmind_are_read_only(self):
        before = self.files()
        self.assertFalse(self.plan()["changed"])
        self.assertEqual(self.plan(eligible=True)["selected_mode"], "maxmind")
        self.assertFalse(self.apply(eligible=True)["changed"])
        self.assertEqual(self.files(), before)

    def test_strict_denial_does_not_mutate(self):
        before = self.files()
        with self.assertRaisesRegex(ValueError, "Strict candidate mode denied"):
            self.apply("candidate", eligible=False)
        self.assertEqual(self.files(), before)

    def test_auto_eligible_then_ineligible_falls_back(self):
        module = mode.rb.output_snapshot(self.config, "module")
        self.assertEqual(self.apply("auto", eligible=True)["to"], self.other)
        result = self.apply("auto", eligible=False)
        self.assertEqual(result["to"], self.active)
        self.assertEqual(result["fallback_reason"], "fixture_ineligible")
        self.assertEqual(mode.rb.output_snapshot(self.config, "module"), module)
        self.assertEqual(mode.baseline.inspect(self.config, self.store), self.pin)

    def test_explicit_maxmind_overrides_eligible_surrogate(self):
        self.apply("candidate", eligible=True)
        result = self.apply("maxmind", eligible=True)
        self.assertEqual(result["selected_mode"], "maxmind")
        self.assertEqual(result["to"], self.active)
        self.assertIsNone(result["fallback_reason"])

    def test_auto_ineligible_already_on_baseline_is_noop(self):
        before = self.files()
        result = self.apply("auto")
        self.assertFalse(result["changed"])
        self.assertEqual(result["fallback_reason"], "fixture_ineligible")
        self.assertEqual(self.files(), before)

    def test_integrity_failure_not_automatic_fallback(self):
        path = self.root / "releases" / self.other / "report.json"
        path.write_bytes(b"bad")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "surrogate integrity"):
            self.apply("auto", eligible=True)
        self.assertEqual(self.files(), before)

    def test_missing_hot_baseline_rejected_without_cold_import(self):
        self.apply("candidate", eligible=True)
        import shutil
        shutil.rmtree(self.root / "releases" / self.active)
        before = self.files()
        with self.assertRaisesRegex(ValueError, "Hot baseline"):
            self.apply("auto")
        self.assertEqual(self.files(), before)

    def test_transaction_error_not_retried_as_fallback(self):
        before = self.files()
        with patch.object(mode.journal, "switch", side_effect=OSError("injected")) as call:
            with self.assertRaisesRegex(OSError, "injected"):
                self.apply("auto", eligible=True)
        call.assert_called_once_with(self.config, self.other)
        self.assertEqual(self.files(), before)

    def test_unknown_mode_or_nonboolean_gate_rejected(self):
        before = self.files()
        for requested, eligible in (("bad", True), ("auto", "true"), ("candidate", 1)):
            with self.assertRaisesRegex(ValueError, "Invalid mode"):
                self.plan(requested, eligible=eligible)
        self.assertEqual(self.files(), before)

    def test_pending_journal_blocks_planning(self):
        mode.journal.kill_at(self.config, self.other, "intent")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "Pending"):
            self.plan("auto")
        self.assertEqual(self.files(), before)

    def test_complete_rehearsal_preserves_live_fixture(self):
        before = fixture.fixture.files(self.root)
        result = mode.rehearsal(self.config, self.root.parent, self.other)
        self.assertEqual(result["scope"], "isolated-mode-policy")
        self.assertTrue(result["controller"]["default_maxmind"])
        self.assertTrue(result["controller"]["strict_denial"])
        self.assertEqual(result["controller"]["activation"]["selected_mode"], "candidate")
        self.assertEqual(result["controller"]["fallback"]["selected_mode"], "maxmind")
        self.assertFalse(result["promotion_authorized"])
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertEqual(fixture.fixture.files(self.root), before)


if __name__ == "__main__":
    unittest.main()
