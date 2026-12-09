"""Same-pin daily orchestration on disposable public copies."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_daily_controller as daily
import test_independent_baseline as fixtures
from geobase_release import publish
from test_server_release import group


class DailyControllerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.BaselineStoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.config = self.fixture.config
        self.root = self.fixture.root
        self.store = self.fixture.store
        self.pin = daily.baseline.pin_active(self.config, self.store)
        self.other = self.fixture.fixture.old
        self.surrogate = {"sha256": self.other,
                          "files": daily.mode.hashes(self.root / "releases" / self.other)}
        self.source = self.root.parent / "source"
        self.source.mkdir()
        (self.source / "geobase").mkdir()
        self.source_config = deepcopy(self.config)
        self.source_config["paths"]["output_geoip_path"] = str(self.source / "geobase/geoip.dat")
        self.calls = 0

    def fake_build(self, source, config, workspace):
        self.calls += 1
        self.assertEqual(source, self.source)
        dst = workspace / "geobase/geoip.dat"
        src = self.store / "releases" / self.pin["sha256"]
        result = publish(src / "geoip.dat", dst, config, src / "report.json")
        return {"sha256": result["sha256"], "rebuilt": self.calls == 1}

    def run_cycle(self, requested="auto", eligible=False, build=None):
        with patch.object(daily, "run_independent_geoip", side_effect=build or self.fake_build):
            return daily.daily_cycle(self.config, self.store, self.surrogate,
                                     self.source, self.source_config, requested, eligible=eligible)

    def test_retains_eligible_then_fallback_on_hit(self):
        daily.mode.apply(self.config, self.store, self.surrogate, "candidate", eligible=True)
        kept = self.run_cycle(eligible=True)
        self.assertTrue(kept["build"]["rebuilt"])
        self.assertFalse(kept["decision"]["changed"])
        self.assertEqual(kept["decision"]["to"], self.other)
        restored = self.run_cycle()
        self.assertFalse(restored["build"]["rebuilt"])
        self.assertEqual(restored["decision"]["to"], self.pin["sha256"])
        self.assertTrue(restored["decision"]["changed"])
        self.assertTrue(restored["pin_unchanged"])
        self.assertFalse(restored["decision"]["promotion_authorized"])

    def test_default_maxmind_noop(self):
        self.assertFalse(self.run_cycle("maxmind", True)["decision"]["changed"])
        self.assertEqual(self.calls, 1)

    def test_strict_denial_before_build(self):
        before = fixtures.fixture.files(self.root.parent)
        with self.assertRaisesRegex(ValueError, "Strict candidate"):
            self.run_cycle("candidate")
        self.assertEqual(self.calls, 0)
        self.assertEqual(fixtures.fixture.files(self.root.parent), before)

    def test_changed_digest_rejected_without_publication_or_pin_change(self):
        before = fixtures.fixture.files(self.root)
        def new(*args):
            return {"sha256": "a" * 64, "rebuilt": True}
        with self.assertRaisesRegex(ValueError, "requires pin rotation"):
            self.run_cycle(build=new)
        self.assertEqual(fixtures.fixture.files(self.root), before)
        self.assertEqual(daily.baseline.inspect(self.config, self.store), self.pin)

    def test_build_failure_does_not_trigger_fallback(self):
        daily.mode.apply(self.config, self.store, self.surrogate, "candidate", eligible=True)
        before = fixtures.fixture.files(self.root)
        def fail(*args):
            raise OSError("injected build failure")
        with self.assertRaisesRegex(OSError, "injected"):
            self.run_cycle(build=fail)
        self.assertEqual(fixtures.fixture.files(self.root), before)

    def test_live_root_rejected(self):
        with self.assertRaisesRegex(ValueError, "separate public copy"):
            daily.daily_cycle(self.config, self.store, self.surrogate,
                              self.source, self.config)
        self.assertEqual(self.calls, 0)


if __name__ == "__main__":
    unittest.main()
