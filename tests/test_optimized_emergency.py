"""Real SIGKILL on synthetic stores: optimized emergency path, no new build/prune."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_active_handoff as hand
import rehearse_emergency_recovery as emergency
import test_pin_rotation as fixtures

life = hand.life


class OptimizedEmergencyTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        return f

    def test_handoff_all_boundaries_through_fallback(self):
        for point in hand.POINTS:
            with self.subTest(point=point):
                f = self.fresh()
                life.fallback(f.config, f.store, f.surrogate)
                with patch.object(life, "run_independent_geoip", side_effect=AssertionError("build")), \
                        patch.object(life.retention, "run", side_effect=AssertionError("prune")):
                    result = hand.exercise(f.config, f.store, f.surrogate,
                                           f.source_config, f.workspace, f.new, point,
                                           via_fallback=True)
                self.assertTrue(result["recovery_via_fallback"])
                expected = f.new if point in hand.POST else f.pin["sha256"]
                self.assertEqual(result["fallback"]["decision"]["to"], expected)
                self.assertFalse(result["fallback"]["decision"]["changed"])
                self.assertGreater(result["verification"]["recovery"]["hits"], 0)

    def test_emergency_pending_journal(self):
        f = self.fresh()
        f.rotate()
        with patch.object(life, "run_independent_geoip", side_effect=AssertionError("build")), \
                patch.object(life.retention, "run", side_effect=AssertionError("prune")):
            result = emergency.exercise(f.config, f.store, f.surrogate,
                                        f.pin["sha256"], "journal-rollback")
        self.assertEqual(result["fallback"]["startup"]["journal"]["action"], "rollback")
        self.assertTrue(result["idempotent"])
        self.assertFalse(result["old_hot_removed"])

    def test_emergency_pending_retention(self):
        f = self.fresh()
        f.rotate()
        with patch.object(life, "run_independent_geoip", side_effect=AssertionError("build")):
            result = emergency.exercise(f.config, f.store, f.surrogate,
                                        f.pin["sha256"], "retention-partial")
        self.assertEqual(result["fallback"]["startup"]["deletion_recovered"], 1)
        self.assertTrue(result["old_hot_removed"])
        self.assertTrue(result["cold_unchanged"])

    def test_corrupt_cold_release_rejected_through_fallback(self):
        f = self.fresh()
        life.fallback(f.config, f.store, f.surrogate)
        hand.kill_at(f.config, f.store, f.source_config, f.workspace, f.new, "journal-latest.json")
        (f.store / "releases" / f.new / "report.json").write_bytes(b"bad")
        before = fixtures.fixtures.fixture.files(f.root.parent)
        with self.assertRaises(ValueError):
            life.fallback(f.config, f.store, f.surrogate)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)
