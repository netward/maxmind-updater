"""Build cache tests using temporary files and synthetic published releases."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from build_cache import run_cached, fingerprint, csv_inputs, geoip_inputs
from generate_module import publish_module


class BuildCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "geobase"
        self.root.mkdir()
        self.source = self.base / "input"
        self.source.write_bytes(b"input")
        self.config = {"paths": {"output_geoip_path": str(self.root / "geoip.dat")},
                       "build": {"country_source": "none"}}
        self.inputs = {"source": self.source}
        self.calls = 0

    def build(self):
        self.calls += 1
        publish_module(b"module\n", self.root)

    def execute(self, builder=None):
        return run_cached(self.base, self.config, "module", self.inputs, builder or self.build)

    def test_unchanged_inputs_skip_and_keep_publication_timestamp(self):
        self.assertTrue(self.execute())
        latest = self.root / "module-latest.json"
        stamp = latest.stat().st_mtime_ns
        self.assertFalse(self.execute())
        self.assertEqual(self.calls, 1)
        self.assertEqual(latest.stat().st_mtime_ns, stamp)

    def test_source_and_config_changes_rebuild(self):
        self.execute()
        self.source.write_bytes(b"inpuT")
        self.assertTrue(self.execute())
        self.config["groups"] = {"test": {"names": ["New"]}}
        self.assertTrue(self.execute())
        self.assertEqual(self.calls, 3)

    def test_corrupt_flat_file_rebuilt(self):
        self.execute()
        (self.root / "module.txt").write_bytes(b"Module\n")
        self.assertTrue(self.execute())
        self.assertEqual((self.root / "module.txt").read_bytes(), b"module\n")

    def test_failed_build_does_not_record_success(self):
        self.execute()
        self.source.write_bytes(b"other")
        def bad():
            raise ValueError("build failed")
        with self.assertRaises(ValueError):
            self.execute(bad)
        self.assertFalse((self.base / "work/build-cache-module.json").exists())
        self.assertTrue(self.execute())

    def test_corrupt_cache_rebuilds(self):
        self.execute()
        (self.base / "work/build-cache-module.json").write_text("{")
        self.assertTrue(self.execute())

    def test_force_and_disabled(self):
        self.execute()
        with patch.dict("os.environ", {"MMU_FORCE_REBUILD": "1"}):
            self.assertTrue(self.execute())
        self.assertTrue(self.execute())
        self.config["build_cache"] = {"enabled": False}
        self.assertTrue(self.execute())

    def test_source_labels_ignore_staging_path(self):
        other = self.base / "other"
        other.write_bytes(self.source.read_bytes())
        self.assertEqual(fingerprint(self.config, "module", self.inputs),
                         fingerprint(self.config, "module", {"source": other}))

    def test_geoip_inputs_include_csv_and_builtin_binary(self):
        self.config["build"] = {"country_source": "builtin", "builtin_geoip_path": "base/test.dat"}
        self.assertEqual(len(csv_inputs(self.base, self.config)), 2)
        inputs = geoip_inputs(self.base, self.config)
        self.assertEqual(inputs["builtin"], self.base / "base/test.dat")
        self.assertIn("builder", inputs)

    def test_geoip_cache_validates_flat_and_immutable_payload(self):
        payload = b"synthetic-dat"
        digest = hashlib.sha256(payload).hexdigest()
        release = self.root / "releases" / digest
        manifest = {"schema_version": 1, "sha256": digest, "version": digest,
                    "size_bytes": len(payload), "published_at": "test",
                    "files": {"geoip": f"releases/{digest}/geoip.dat",
                              "sha256": f"releases/{digest}/geoip.dat.sha256"}}
        def build():
            self.calls += 1
            release.mkdir(parents=True, exist_ok=True)
            for dst in (release, self.root):
                (dst / "geoip.dat").write_bytes(payload)
                (dst / "geoip.dat.sha256").write_text(digest + "\n")
            (release / "manifest.json").write_text(json.dumps(manifest))
            (release / "report.json").write_text("{}")
            (self.root / "latest.json").write_text(json.dumps(manifest))
            (self.root / "version.json").write_text(json.dumps(
                {"file": "geoip.dat", "sha256": digest, "updated_at": "test"}))
        def execute():
            return run_cached(self.base, self.config, "geoip", self.inputs, build)
        self.assertTrue(execute())
        self.assertFalse(execute())
        (release / "geoip.dat").write_bytes(b"X" + payload[1:])
        self.assertTrue(execute())
        self.assertEqual(self.calls, 2)


if __name__ == "__main__":
    unittest.main()
