"""Real killed child rotation checkpoints with small isolated fixture DATs."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_rotation_crash as crash
import test_pin_rotation as fixture


class RotationCrashTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.PinRotationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_all_rotation_boundaries(self):
        # Each case receives a fresh isolated fixture.
        for point in crash.POINTS:
            with self.subTest(point=point):
                f = fixture.PinRotationTests()
                f.setUp()
                try:
                    result = crash.exercise(f.config, f.store, f.surrogate,
                                            f.source_config, f.workspace, f.new, point)
                    self.assertEqual(result["signal"], "SIGKILL")
                    self.assertEqual(result["pin_after_kill"], f.new if point == "after-pin" else f.pin["sha256"])
                    self.assertTrue(result["obsolete_hot_removed"])
                    self.assertTrue(result["old_cold_preserved"])
                    self.assertEqual(result["fallback"]["to"], f.new)
                finally:
                    f.doCleanups()

    def test_unsafe_scratch_rejected(self):
        f = self.f
        scratch = f.root / "releases" / (".rotation-" + f.new)
        scratch.symlink_to(f.store, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            f.rotate()
        self.assertEqual(crash.baseline.inspect(f.config, f.store), f.pin)

    def test_scratch_retry_after_hot_import(self):
        f = self.f
        crash.kill_at(f.config, f.store, f.surrogate, f.source_config,
                      f.workspace, f.new, "hot-staged")
        scratch = f.root / "releases" / (".rotation-" + f.new)
        self.assertTrue(scratch.is_dir())
        self.assertTrue(f.rotate()["changed"])
        self.assertFalse(scratch.exists())


if __name__ == "__main__":
    unittest.main()
