"""Disk guard tests; no filesystem filling or live path modification."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from disk_guard import MIB, DiskSpaceError, require_space, settings, existing_parent


class DiskGuardTests(unittest.TestCase):
    def config(self, mb=100, percent=5):
        return {"disk_guard": {"enabled": True, "min_free_mb": mb,
                               "min_free_percent": percent}}

    def test_stricter_percent_reserve(self):
        with patch("disk_guard.filesystem", return_value=(1, Path("/test"), 10000*MIB, 499*MIB)):
            with self.assertRaises(DiskSpaceError):
                require_space(self.config(), "test", [(Path("/test"), 0)])

    def test_absolute_reserve_and_write_budget(self):
        with patch("disk_guard.filesystem", return_value=(1, Path("/test"), 1000*MIB, 120*MIB)):
            require_space(self.config(), "test", [(Path("/test"), 20*MIB)])
            with self.assertRaises(DiskSpaceError):
                require_space(self.config(), "test", [(Path("/test"), 21*MIB)])

    def test_same_filesystem_aggregates_writes(self):
        with patch("disk_guard.filesystem", return_value=(1, Path("/test"), 1000*MIB, 125*MIB)):
            with self.assertRaises(DiskSpaceError):
                require_space(self.config(), "test", [(Path("/a"), 15*MIB), (Path("/b"), 15*MIB)])

    def test_separate_filesystems_have_independent_reserves(self):
        with patch("disk_guard.filesystem", side_effect=[
                (1, Path("/a"), 1000*MIB, 900*MIB),
                (2, Path("/b"), 1000*MIB, 105*MIB)]):
            with self.assertRaisesRegex(DiskSpaceError, "/b"):
                require_space(self.config(), "test", [(Path("/a"), 20*MIB), (Path("/b"), 6*MIB)])

    def test_disabled_does_not_inspect_filesystems(self):
        with patch("disk_guard.filesystem") as inspect:
            require_space({"disk_guard": {"enabled": False}}, "test", [(Path("/a"), 0)])
            inspect.assert_not_called()

    def test_validation(self):
        for bad in ({"enabled": "true"}, {"min_free_mb": -1},
                    {"min_free_mb": True}, {"min_free_percent": 101}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings({"disk_guard": bad})

    def test_nonexistent_destination_uses_existing_parent(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "not-created" / "file"
            self.assertEqual(existing_parent(path), Path(temp))
            self.assertFalse(path.parent.exists())

    def test_preflight_module_uses_managed_work_not_system_tmp(self):
        from disk_guard import preflight
        base = Path("/managed")
        config = {"paths": {"output_geoip_path": "/managed/geobase/geoip.dat"},
                  "module": {"enabled": True}}
        with patch("disk_guard.require_space") as check:
            preflight(base, config)
        requests = check.call_args.args[2]
        self.assertIn((base / "work", 0), requests)
        self.assertIn((base / "geobase/module-releases", 0), requests)
        self.assertTrue(all(path.is_relative_to(base) for path, _ in requests))

    def test_available_not_reserved_blocks(self):
        from types import SimpleNamespace
        from disk_guard import filesystem
        with tempfile.TemporaryDirectory() as temp:
            info = SimpleNamespace(f_frsize=1024, f_bsize=4096, f_blocks=1000,
                                   f_bavail=20, f_bfree=500)
            with patch("disk_guard.os.statvfs", return_value=info):
                self.assertEqual(filesystem(Path(temp))[3], 20*1024)


if __name__ == "__main__":
    unittest.main()
