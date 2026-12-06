"""Rollback tests with real publication functions and temporary directories."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from geobase_release import publish
from generate_module import publish_module
from rollback_release import rollback
from test_server_release import group


class RollbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = {"paths": {"output_geoip_path": str(self.root / "geoip.dat")},
                       "groups": {"google": {"names": ["Google"]}},
                       "build": {"country_source": "none", "include_private": False}}
        self.report = self.root / "report.json"
        self.report.write_text('{"google":{"cidr_count":1}}')
        self.dat = self.root / "built.dat"
        self.dat.write_bytes(group("google"))
        self.old = publish(self.dat, self.root / "geoip.dat", self.config, self.report)
        self.dat.write_bytes(group("google", b"\x01\x01\x01\x01"))
        self.new = publish(self.dat, self.root / "geoip.dat", self.config, self.report)
        self.first_module = b"#!name=Old\n[Rule]\nDOMAIN-SUFFIX,ru,DIRECT\n"
        self.second_module = b"#!name=New\n[Rule]\nDOMAIN-SUFFIX,ru,DIRECT\n"
        self.old_m = publish_module(self.first_module, self.root)
        self.new_m = publish_module(self.second_module, self.root)

    def test_geoip_rollback_and_independent_module(self):
        rollback(self.config, "geoip", self.old["sha256"], True)
        self.assertEqual(json.loads((self.root / "latest.json").read_text()), self.old)
        self.assertEqual((self.root / "geoip.dat").read_bytes(), group("google"))
        self.assertEqual((self.root / "geoip.dat.bak").read_bytes(), self.dat.read_bytes())
        self.assertEqual(json.loads((self.root / "module-latest.json").read_text()), self.new_m)

    def test_module_dry_run_and_apply(self):
        rollback(self.config, "module", self.old_m["sha256"])
        self.assertEqual((self.root / "module.txt").read_bytes(), self.second_module)
        rollback(self.config, "module", self.old_m["sha256"], True)
        self.assertEqual((self.root / "module.txt").read_bytes(), self.first_module)
        self.assertEqual(json.loads((self.root / "module-latest.json").read_text()), self.old_m)
        self.assertEqual(json.loads((self.root / "latest.json").read_text()), self.new)

    def test_corrupted_immutable_rejected(self):
        path = self.root / self.old_m["files"]["module"]
        path.write_bytes(b"corruption")
        with self.assertRaises(ValueError):
            rollback(self.config, "module", self.old_m["sha256"], True)
        self.assertEqual((self.root / "module.txt").read_bytes(), self.second_module)

    def test_failure_during_commit_restores_flat_files(self):
        import os
        real = os.replace
        pointer = self.root / "module-latest.json"
        def fail_pointer(src, dst):
            if Path(dst) == pointer:
                raise OSError("test failure")
            return real(src, dst)
        with patch("rollback_release.os.replace", side_effect=fail_pointer):
            with self.assertRaises(OSError):
                rollback(self.config, "module", self.old_m["sha256"], True)
        self.assertEqual((self.root / "module.txt").read_bytes(), self.second_module)
        self.assertEqual(json.loads(pointer.read_text()), self.new_m)
        self.assertEqual((self.root / "module.txt.sha256").read_text().strip(), self.new_m["sha256"])

    def test_invalid_id_and_symlink_rejected(self):
        with self.assertRaises(ValueError):
            rollback(self.config, "module", "../outside", True)
        target = self.root / "module.txt"
        target.unlink()
        target.symlink_to(self.root / self.new_m["files"]["module"])
        with self.assertRaises(ValueError):
            rollback(self.config, "module", self.old_m["sha256"], True)

if __name__ == "__main__":
    unittest.main()
