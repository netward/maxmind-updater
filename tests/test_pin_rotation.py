"""Three-release pin rotation, without production or provider data."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_pin_rotation as rotation
import test_independent_baseline as fixtures
from geobase_release import publish
from test_server_release import group


class PinRotationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.BaselineStoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.config = self.fixture.config
        self.root = self.fixture.root
        self.store = self.fixture.store
        self.pin = rotation.baseline.pin_active(self.config, self.store)
        self.other = self.fixture.fixture.old
        self.surrogate = {"sha256": self.other,
                          "files": rotation.mode.hashes(self.root / "releases" / self.other)}
        self.source = self.root.parent / "source"
        self.source.mkdir()
        (self.source / "geobase").mkdir()
        self.source_config = deepcopy(self.config)
        self.source_config["paths"]["output_geoip_path"] = str(self.source / "geobase/geoip.dat")
        self.workspace = self.root.parent / "independent-cache"
        self.workspace.mkdir(mode=0o700)
        self.local = deepcopy(self.config)
        self.local["paths"]["output_geoip_path"] = str(self.workspace / "geobase/geoip.dat")
        dat = self.workspace / "built.dat"
        dat.write_bytes(group("google", b"\\x09\\x09\\x09\\x09") + group("private", b"\\x0a\\x00\\x00\\x00", 8))
        report = self.workspace / "report.json"
        report.write_text('{"google":{"cidr_count":1}}')
        self.new = publish(dat, Path(self.local["paths"]["output_geoip_path"]), self.local, report)["sha256"]
        rotation.mode.apply(self.config, self.store, self.surrogate, "candidate", eligible=True)

    def rotate(self, digest=None):
        return rotation.rotate(self.config, self.store, self.surrogate,
                               self.source_config, self.workspace, digest or self.new)

    def test_rotate_keeps_surrogate_then_fallback_uses_new_pin(self):
        result = self.rotate()
        self.assertTrue(result["changed"])
        self.assertTrue(result["old_preserved"])
        self.assertEqual(rotation.baseline.inspect(self.config, self.store)["sha256"], self.new)
        self.assertEqual(rotation.rb.output_snapshot(self.config, "geoip")["geoip.dat"], self.other)
        self.assertEqual(rotation.mode.apply(self.config, self.store, self.surrogate, "auto")["to"], self.new)

    def test_idempotent_rotation(self):
        self.rotate()
        before = fixtures.fixture.files(self.root.parent)
        self.assertFalse(self.rotate()["changed"])
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_precommit_failure_leaves_old_pin_and_retry_succeeds(self):
        with patch.object(rotation, "_atomic_write", side_effect=OSError("injected")):
            with self.assertRaisesRegex(OSError, "injected"):
                self.rotate()
        self.assertEqual(rotation.baseline.inspect(self.config, self.store), self.pin)
        self.assertEqual(rotation.rb.output_snapshot(self.config, "geoip")["geoip.dat"], self.other)
        self.assertTrue(self.rotate()["changed"])

    def test_surrogate_collision_rejected(self):
        before = fixtures.fixture.files(self.root.parent)
        with self.assertRaisesRegex(ValueError, "collides"):
            self.rotate(self.other)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_requires_active_surrogate(self):
        rotation.mode.apply(self.config, self.store, self.surrogate, "maxmind")
        with self.assertRaisesRegex(ValueError, "active surrogate"):
            self.rotate()
        self.assertEqual(rotation.baseline.inspect(self.config, self.store), self.pin)

    def test_corrupt_independent_release_rejected(self):
        (self.workspace / "geobase/releases" / self.new / "geoip.dat").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.rotate()
        self.assertEqual(rotation.baseline.inspect(self.config, self.store), self.pin)

    def test_existing_hot_report_collision_rejected(self):
        src = self.workspace / "geobase/releases" / self.new
        hot = self.root / "releases" / self.new
        rotation.copy_verified(self.config, src, hot)
        (hot / "report.json").write_text('{"google":{"cidr_count":1,"extra":true}}')
        with self.assertRaisesRegex(ValueError, "report differs"):
            self.rotate()
        self.assertEqual(rotation.baseline.inspect(self.config, self.store), self.pin)

    def test_previous_baseline_regression_rejected(self):
        # Inject the existing validator's regression rejection at the
        # explicit old-manifest comparison, not the surrogate.
        with patch.object(rotation, "validate_build", side_effect=ValueError("shrank")) as validate:
            with self.assertRaisesRegex(ValueError, "shrank"):
                self.rotate()
        self.assertEqual(validate.call_args.args[3]["sha256"], self.pin["sha256"])
        self.assertEqual(rotation.baseline.inspect(self.config, self.store), self.pin)


if __name__ == "__main__":
    unittest.main()
