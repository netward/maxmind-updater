"""Offline release retention tests."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from release_retention import run, STATE_NAME

HOUR = 3600 * 10**9
NOW = 1000 * HOUR


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {"paths": {"output_geoip_path": str(self.root / "geoip.dat")},
                       "retention": {"enabled": True, "keep_last": 2, "min_age_hours": 48}}

    def release(self, store, n, age, active=False):
        filename, key, latest = (("geoip.dat", "geoip", "latest.json") if store == "releases"
                                 else ("module.txt", "module", "module-latest.json"))
        payload = f"{store}:{n}".encode()
        digest = hashlib.sha256(payload).hexdigest()
        path = self.root / store / digest
        path.mkdir(parents=True)
        (path / filename).write_bytes(payload)
        (path / (filename + ".sha256")).write_text(digest + "\n")
        if store == "releases":
            (path / "report.json").write_text("{}")
        manifest = {"schema_version": 1, "version": digest, "sha256": digest,
                    "size_bytes": len(payload),
                    "files": {key: f"{store}/{digest}/{filename}",
                              "sha256": f"{store}/{digest}/{filename}.sha256"}}
        (path / "manifest.json").write_text(json.dumps(manifest))
        os.utime(path, ns=(NOW-age*HOUR, NOW-age*HOUR))
        if active:
            (self.root / latest).write_text(json.dumps(manifest))
        return path

    def execute(self, hours=0, dry=False):
        return run(self.config, dry_run=dry, now_ns=NOW+hours*HOUR)

    def test_both_stores_first_observation_then_cleanup(self):
        old = []
        for store in ("releases", "module-releases"):
            old.append(self.release(store, 0, 100))
            self.release(store, 1, 80)
            self.release(store, 2, 1, active=True)
        self.assertEqual(self.execute(), 0)
        self.assertEqual(self.execute(47), 0)
        self.assertEqual(self.execute(48), 2)
        self.assertTrue(all(not p.exists() for p in old))
        for store in ("releases", "module-releases"):
            self.assertEqual(len(list((self.root / store).iterdir())), 2)

    def test_active_older_than_latest_is_protected(self):
        active = self.release("releases", 0, 100, active=True)
        old = self.release("releases", 1, 90)
        self.release("releases", 2, 30)
        self.release("releases", 3, 10)
        self.execute()
        self.assertEqual(self.execute(49), 1)
        self.assertTrue(active.exists())
        self.assertFalse(old.exists())

    def test_dry_run_never_advances_grace_or_deletes(self):
        old = self.release("releases", 0, 100)
        self.release("releases", 1, 30)
        self.release("releases", 2, 1, active=True)
        self.execute(dry=True)
        self.assertFalse((self.root / STATE_NAME).exists())
        self.execute(50)
        self.assertEqual(self.execute(98, dry=True), 1)
        self.assertTrue(old.exists())
        self.assertEqual(self.execute(98), 1)

    def test_republished_old_hash_restarts_grace(self):
        old = self.release("releases", 0, 100)
        self.release("releases", 1, 30)
        self.release("releases", 2, 1, active=True)
        self.execute()
        os.utime(old, ns=(NOW+HOUR, NOW+HOUR))
        # Two newer publications push the reactivated release out of the
        # protected set again before the next cleanup.
        self.release("releases", 3, -2)
        self.release("releases", 4, -3, active=True)
        self.assertEqual(self.execute(50), 0)
        self.assertTrue(old.exists())
        self.assertEqual(self.execute(97), 0)
        self.assertTrue(old.exists())
        self.assertEqual(self.execute(98), 3)
        self.assertFalse(old.exists())

    def test_invalid_module_manifest_blocks_dat_deletion(self):
        old = self.release("releases", 0, 100)
        self.release("releases", 1, 30)
        self.release("releases", 2, 1, active=True)
        self.release("module-releases", 0, 1, active=True)
        self.execute()
        (self.root / "module-latest.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.execute(50)
        self.assertTrue(old.exists())

    def test_symlink_and_unknown_entries(self):
        old = self.release("releases", 0, 100)
        self.release("releases", 1, 30)
        self.release("releases", 2, 1, active=True)
        unknown = self.root / "releases" / ".release-tmp"
        unknown.mkdir()
        self.execute()
        symlink = self.root / "releases" / ("a"*64)
        symlink.symlink_to(old, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.execute(50)
        self.assertTrue(old.exists())
        symlink.unlink()
        self.assertEqual(self.execute(50), 1)
        self.assertTrue(unknown.exists())

    def test_disabled_default_and_invalid_options(self):
        self.config.pop("retention")
        self.assertEqual(self.execute(), 0)
        self.assertFalse((self.root / STATE_NAME).exists())
        for options in ({"enabled": True, "keep_last": 0},
                        {"enabled": True, "min_age_hours": 1}):
            self.config["retention"] = options
            with self.assertRaises(ValueError):
                self.execute()

    def test_corrupt_state_fails_closed(self):
        old = self.release("releases", 0, 100)
        self.release("releases", 1, 30)
        self.release("releases", 2, 1, active=True)
        self.execute()
        (self.root / STATE_NAME).write_text("{}")
        with self.assertRaises(ValueError):
            self.execute(50)
        self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()
