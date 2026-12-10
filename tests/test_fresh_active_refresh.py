"""Fresh active refresh: real cache/publication with synthetic converter boundary."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_fresh_active_refresh as fresh
import test_independent_build_cache as fixtures
from geobase_release import publish
from generate_module import publish_module
from test_server_release import group


class FreshActiveRefreshTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.IndependentCacheTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        self.evidence = f.root / "mmu-public-rollback-synthetic"
        self.evidence.mkdir(mode=0o700)
        root = self.evidence / "geobase"
        root.mkdir(mode=0o700)
        store = self.evidence / "baseline-store"
        store.mkdir(mode=0o700)
        (store / "releases").mkdir(mode=0o700)
        config = deepcopy(f.config)
        config["paths"]["output_geoip_path"] = str(root / "geoip.dat")
        report = f.root / "report.json"
        report.write_text('{"google":{"cidr_count":1}}')
        dat = f.root / "fixture.dat"

        def make(ip, output, cfg):
            dat.write_bytes(group("google", bytes((ip, ip, ip, ip))) +
                            group("private", b"\\x0a\\x00\\x00\\x00", 8) +
                            group("us", bytes((1, 1, 1, 1))) +
                            group("cn", bytes((2, 2, 2, 2))))
            return publish(dat, output, cfg, report)["sha256"]

        self.old = make(3, root / "geoip.dat", config)
        fresh.baseline.pin_active(config, store)
        self.other = make(4, root / "geoip.dat", config)
        self.prior = make(5, root / "geoip.dat", config)
        fresh.baseline.pin_active(config, store)
        publish_module(b"#!name=Test\n[Rule]\n", root, config)
        self.expected = make(8, f.public / "geoip.dat", f.config)
        publish_module(b"#!name=Live\n[Rule]\n", f.public, f.config)

    def fake_generate(self, base, config, generated):
        self.assertEqual(base, self.f.source)
        self.f.workspace = generated.parent
        self.f.fake_generate(base, config, generated)

    def execute(self):
        with patch("generate_asn_groups.generate", side_effect=self.fake_generate), \
                patch("build_geoip_dat.build_geoip", side_effect=self.f.fake_build):
            return fresh.rehearsal(self.f.config, self.f.source, self.evidence,
                                   self.f.root, builder=self.f.converter)

    def test_real_cache_refresh_new_current_digest_not_historical_pin(self):
        result = self.execute()
        self.assertEqual(result["old"], self.old)
        self.assertEqual(result["historical_pin"], self.prior)
        self.assertEqual(result["new"], self.expected)
        self.assertEqual(result["audit"]["active"], self.expected)
        self.assertTrue(result["refresh"]["build"]["rebuilt"])
        self.assertFalse(result["repeat"]["build"]["rebuilt"])
        self.assertTrue(result["repeat_bytewise_unchanged"])
        self.assertTrue(result["new_hot_cold_equal"])
        self.assertEqual(self.f.calls, 1)

    def test_mismatch_live_digest_fails_closed_in_isolated_copy(self):
        # Synthetic converter always returns 8; replace live with historical C.
        cfg = self.f.config
        source = self.evidence / "geobase/releases" / self.prior
        publish(source / "geoip.dat", self.f.public / "geoip.dat", cfg, source / "report.json")
        before = fresh.evidence_tools.snapshot_files(self.evidence)
        live = fresh.rb.output_snapshot(cfg, "geoip")
        with self.assertRaisesRegex(ValueError, "Fresh active handoff postcondition"):
            self.execute()
        self.assertEqual(fresh.evidence_tools.snapshot_files(self.evidence), before)
        self.assertEqual(fresh.rb.output_snapshot(cfg, "geoip"), live)

    def test_rejects_live_equal_old_before_copy(self):
        cfg = self.f.config
        source = self.evidence / "geobase/releases" / self.old
        publish(source / "geoip.dat", self.f.public / "geoip.dat", cfg, source / "report.json")
        with self.assertRaisesRegex(ValueError, "distinct current MaxMind"):
            self.execute()
        self.assertEqual(self.f.calls, 0)
        self.assertFalse(list(self.f.root.glob("mmu-fresh-active-*")))


if __name__ == "__main__":
    unittest.main()
