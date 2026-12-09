"""Independent cache regression tests with synthetic converter output."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from build_cache import run_independent_geoip, csv_inputs
from geobase_release import publish
from test_server_release import group


class IndependentCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        self.public = self.source / "geobase"
        self.public.mkdir(parents=True)
        self.workspace = self.root / "independent"
        self.workspace.mkdir(mode=0o700)
        self.config = {"paths": {"output_geoip_path": str(self.public / "geoip.dat")},
                       "groups": {"google": {"names": ["Google"]}},
                       "build": {"country_source": "maxmind", "include_private": True, "min_country_tags": 2},
                       "disk_guard": {"enabled": False}}
        for path in csv_inputs(self.source, self.config).values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        self.converter = self.source / "converter"
        self.converter.write_bytes(b"converter fixture")
        self.calls = 0

    def fake_generate(self, base, config, generated):
        self.assertEqual(base, self.source)
        self.assertEqual(generated, self.workspace / "generated")
        generated.mkdir(exist_ok=True)

    def fake_build(self, base, config, generated, builder, *, strict_reuse=False, checkpoint=lambda _: None):
        self.calls += 1
        self.assertEqual(builder, self.converter)
        dat = generated / "geoip.dat"
        report = generated / "report.json"
        dat.write_bytes(group("google", bytes((8, 8, 8, 8))) +
                        group("private", bytes((10, 0, 0, 0)), 8) +
                        group("us", bytes((1, 1, 1, 1))) +
                        group("cn", bytes((2, 2, 2, 2))))
        report.write_text('{"google":{"cidr_count":1}}')
        checkpoint("converter-finished")
        publish(dat, Path(config["paths"]["output_geoip_path"]), config, report,
                strict_reuse=strict_reuse, checkpoint=checkpoint)

    def execute(self, build=None, *, checkpoint=lambda _: None):
        with patch("generate_asn_groups.generate", side_effect=self.fake_generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build or self.fake_build):
            return run_independent_geoip(self.source, self.config, self.workspace,
                                         builder=self.converter, checkpoint=checkpoint)

    def test_public_changes_do_not_invalidate_independent_cache(self):
        public = self.public / "geoip.dat"
        public.write_bytes(b"public original")
        first = self.execute()
        self.assertTrue(first["rebuilt"])
        self.assertEqual(public.read_bytes(), b"public original")
        public.write_bytes(b"public surrogate")
        self.assertEqual(self.execute(), {"rebuilt": False, "sha256": first["sha256"]})
        self.assertEqual(public.read_bytes(), b"public surrogate")
        self.assertEqual(self.calls, 1)
        self.assertTrue((self.workspace / "work/build-cache-maxmind-baseline.json").is_file())
        self.assertFalse((self.source / "work").exists())

    def test_input_change_rebuilds(self):
        self.execute()
        next(iter(csv_inputs(self.source, self.config).values())).write_bytes(b"changed")
        self.assertTrue(self.execute()["rebuilt"])
        self.assertEqual(self.calls, 2)

    def test_corrupt_flat_output_rebuilds(self):
        self.execute()
        (self.workspace / "geobase/geoip.dat").write_bytes(b"corrupt")
        self.assertTrue(self.execute()["rebuilt"])
        self.assertEqual(self.calls, 2)

    def test_failed_build_invalidates_record(self):
        self.execute()
        self.converter.write_bytes(b"changed")
        def fail(*args, **kwargs):
            raise ValueError("failed")
        with self.assertRaisesRegex(ValueError, "failed"):
            self.execute(fail)
        self.assertFalse((self.workspace / "work/build-cache-maxmind-baseline.json").exists())
        self.assertTrue(self.execute()["rebuilt"])

    def test_unsafe_workspace_rejected(self):
        for workspace in (self.source, self.public):
            with self.assertRaises(ValueError):
                run_independent_geoip(self.source, self.config, workspace, builder=self.converter)
        (self.workspace / "generated").symlink_to(self.public, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Unsafe baseline workspace"):
            self.execute()

    def test_non_maxmind_country_rejected(self):
        self.config["build"]["country_source"] = "builtin"
        with self.assertRaisesRegex(ValueError, "MaxMind Country"):
            self.execute()


if __name__ == "__main__":
    unittest.main()
