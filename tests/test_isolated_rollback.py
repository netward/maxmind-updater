"""Rollback rehearsal is offline and confined to a disposable publication copy."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "server"))
import rehearse_public_rollback as rollback
from geobase_release import publish
from generate_module import publish_module
from test_server_release import group


def files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class IsolatedRollbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.public = self.base / "public"
        self.config = {
            "paths": {"output_geoip_path": str(self.public / "geoip.dat")},
            "groups": {"google": {"names": ["Google"]}},
            "build": {"include_private": True, "country_source": "none"},
            "disk_guard": {"enabled": False},
        }
        dat = self.base / "build.dat"
        report = self.base / "report.json"
        report.write_text(json.dumps({"google": {"cidr_count": 1}}))
        digests = []
        for address in (b"\x08\x08\x08\x08", b"\x01\x01\x01\x01"):
            dat.write_bytes(group("google", address) + group("private", b"\x0a\x00\x00\x00", 8))
            digests.append(publish(dat, self.public / "geoip.dat", self.config, report)["sha256"])
        self.old, self.active = digests
        publish_module(b"#!name=Test\n[Rule]\n", self.public)

    def test_roundtrip_preserves_source_and_module(self):
        before = files(self.public)
        result = rollback.rehearse(self.config, self.base, self.old)
        self.assertEqual(result["rollback"]["to"], self.old)
        self.assertEqual(result["restore"]["to"], self.active)
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(files(self.public), before)
        root = Path(result["workspace"]) / "geobase"
        self.assertEqual(hashlib.sha256((root / "geoip.dat").read_bytes()).hexdigest(), self.active)
        self.assertEqual(hashlib.sha256((root / "geoip.dat.bak").read_bytes()).hexdigest(), self.old)

    def test_corrupt_target_rejected_without_writes(self):
        (self.public / "releases" / self.old / "geoip.dat").write_bytes(b"bad")
        before = files(self.public)
        with self.assertRaises(ValueError):
            rollback.rehearse(self.config, self.base, self.old)
        self.assertEqual(files(self.public), before)
        self.assertEqual(list(self.base.glob("mmu-public-rollback-*")), [])

    def test_invalid_target_manifest_rejected(self):
        manifest = self.public / "releases" / self.old / "manifest.json"
        value = json.loads(manifest.read_text())
        value["tags"] = ["bogus"]
        manifest.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, "metadata"):
            rollback.rehearse(self.config, self.base, self.old)

    def test_symlink_target_rejected(self):
        path = self.public / "releases" / self.old / "report.json"
        saved = self.base / "saved.json"
        path.rename(saved)
        path.symlink_to(saved)
        with self.assertRaises(ValueError):
            rollback.rehearse(self.config, self.base, self.old)

    def test_same_target_and_nested_workspace_rejected(self):
        with self.assertRaisesRegex(ValueError, "distinct"):
            rollback.rehearse(self.config, self.base, self.active)
        with self.assertRaisesRegex(ValueError, "parent"):
            rollback.rehearse(self.config, self.public, self.old)

    def test_manifest_last_and_rollback_on_each_commit_failure(self):
        # The fixture itself is disposable; the live-source CLI never calls
        # switch_isolated on the source directory.
        before = files(self.public)
        replace = rollback.os.replace
        names = ["geoip.dat.bak", "geoip.dat", "geoip.dat.sha256", "version.json", "latest.json"]
        for fail in names:
            seen = []
            def inject(src, dst):
                if Path(src).name.startswith("new-") and Path(dst).parent == self.public:
                    seen.append(Path(dst).name)
                    if Path(dst).name == fail:
                        raise OSError("injected replace failure")
                return replace(src, dst)
            with self.subTest(fail=fail), patch.object(rollback.os, "replace", side_effect=inject):
                with self.assertRaisesRegex(OSError, "injected"):
                    rollback.switch_isolated(self.config, self.old)
            self.assertEqual(seen, names[:names.index(fail) + 1])
            self.assertEqual(files(self.public), before)
            self.assertEqual(list(self.public.glob(".switch-*")), [])

    def test_failed_postcondition_restores_original(self):
        before = files(self.public)
        snapshot = rollback.output_snapshot
        calls = 0
        def fail_second(config, kind):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("injected postcondition")
            return snapshot(config, kind)
        with patch.object(rollback, "output_snapshot", side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, "postcondition"):
                rollback.switch_isolated(self.config, self.old)
        self.assertEqual(files(self.public), before)

    def test_noop_preserves_files(self):
        before = files(self.public)
        self.assertFalse(rollback.switch_isolated(self.config, self.active)["changed"])
        self.assertEqual(files(self.public), before)


if __name__ == "__main__":
    unittest.main()
