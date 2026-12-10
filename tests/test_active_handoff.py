"""Active baseline handoff and guard regressions with real child SIGKILL."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_active_handoff as crash
import test_pin_rotation as fixtures

hand, life = crash.hand, crash.life


class ActiveHandoffTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        life.fallback(f.config, f.store, f.surrogate)
        return f

    def kill(self, f, point):
        crash.kill_at(f.config, f.store, f.source_config, f.workspace, f.new, point)

    def test_all_boundaries(self):
        for point in crash.POINTS:
            with self.subTest(point=point):
                f = self.fresh()
                result = crash.exercise(f.config, f.store, f.surrogate,
                                        f.source_config, f.workspace, f.new, point)
                self.assertEqual(result["recovered"], f.new if point in crash.POST else f.pin["sha256"])
                self.assertTrue(result["writers_blocked"])
                self.assertEqual(set(result["phase_seconds"]), {
                    "initial_validation", "sigkill", "writer_guards", "recovery",
                    "recovery_postcheck", "retry", "final_audit"})
                self.assertEqual(result["phase_seconds"]["recovery"], result["recovery_seconds"])
                self.assertTrue(all(v >= 0 for v in result["phase_seconds"].values()))

    def test_single_checkpoint_per_service(self):
        for point in crash.POINTS:
            self.assertEqual(crash.single_point([point]), point)
        for points in ([], ["bad"], list(crash.POINTS), [crash.POINTS[0]] * 2):
            with self.subTest(points=points):
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    crash.single_point(points)

    def test_corrupt_new_cold_before_recovery_fails_closed(self):
        f = self.fresh()
        self.kill(f, "journal-latest.json")
        (f.store / "releases" / f.new / "report.json").write_bytes(b"bad")
        before = fixtures.fixtures.fixture.files(f.root.parent)
        with self.assertRaises(ValueError):
            life.startup(f.config, f.store)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)

    def test_conflicting_retention_blocks_recovery(self):
        f = self.fresh()
        self.kill(f, "handoff-intent")
        (f.root / life.retention.PREP).write_bytes(b"partial")
        before = fixtures.fixtures.fixture.files(f.root.parent)
        with self.assertRaisesRegex(ValueError, "Conflicting lifecycle"):
            life.startup(f.config, f.store)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)

    def test_recovery_retries_after_pin_write_failure(self):
        f = self.fresh()
        self.kill(f, "publication-committed")
        with patch.object(hand, "write_stage", side_effect=OSError("injected")):
            with self.assertRaisesRegex(OSError, "injected"):
                life.startup(f.config, f.store)
        self.assertEqual(life.baseline.inspect(f.config, f.store), f.pin)
        self.assertEqual(life.startup(f.config, f.store)["pin"], f.new)

    def test_active_surrogate_cannot_use_handoff(self):
        f = self.fresh()
        life.mode.apply(f.config, f.store, f.surrogate, "candidate", eligible=True)
        before = fixtures.fixtures.fixture.files(f.root.parent)
        with self.assertRaisesRegex(ValueError, "active pinned MaxMind"):
            hand.handoff(f.config, f.store, f.source_config, f.workspace, f.new)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root.parent), before)

    def test_unknown_pin_stage_without_intent_rejected(self):
        f = self.fresh()
        (f.store / hand.PIN_STAGE).write_bytes(b"partial")
        with self.assertRaisesRegex(ValueError, "without intent"):
            life.startup(f.config, f.store)


if __name__ == "__main__":
    unittest.main()
