"""Actual process contention, not simulated lock wait or elapsed time."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_prepared_contention as contention
import test_pin_rotation as fixtures


class PreparedContentionTests(unittest.TestCase):
    def test_commit_and_crash_contention(self):
        for point in contention.POINTS:
            with self.subTest(point=point):
                f = fixtures.PinRotationTests()
                f.setUp()
                self.addCleanup(f.doCleanups)
                contention.mode.apply(f.config, f.store, f.surrogate, "maxmind")
                result = contention.exercise(f.config, f.store, f.surrogate,
                                             f.source_config, f.workspace, f.new, point)
                self.assertTrue(result["contention_proven"])
                self.assertTrue(result["lease_clear"])
                self.assertEqual(result["active"], f.pin["sha256"] if point == "rollback" else f.new)
                emergency = result["emergency"]
                self.assertGreater(emergency["lock_wait_seconds"], 0)
                self.assertGreater(emergency["verification"]["parses"], 0)
                self.assertEqual(emergency["verification"]["calls"],
                                 emergency["verification"]["parses"] + emergency["verification"]["hits"])
                for key in ("fence_seconds", "prepared_recovery_seconds", "fallback_seconds"):
                    self.assertGreaterEqual(emergency[key], 0)
                self.assertEqual(result["sla_pass"], emergency["elapsed_seconds"] <= 30)
