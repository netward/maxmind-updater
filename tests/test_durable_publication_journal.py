"""Crash tests use real killed child processes, only in disposable stores."""
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "server"))
import rehearse_public_crash as crash
from geobase_release import publish
from generate_module import publish_module
from test_server_release import group


def files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class DurableJournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "geobase"
        self.root.mkdir(mode=0o700)
        self.config = {"paths": {"output_geoip_path": str(self.root / "geoip.dat")},
                       "groups": {"google": {"names": ["Google"]}},
                       "build": {"include_private": True, "country_source": "none"},
                       "disk_guard": {"enabled": False}}
        dat, report = self.base / "built.dat", self.base / "report.json"
        report.write_text(json.dumps({"google": {"cidr_count": 1}}))
        digests = []
        for address in (b"\x08\x08\x08\x08", b"\x01\x01\x01\x01"):
            dat.write_bytes(group("google", address) + group("private", b"\x0a\x00\x00\x00", 8))
            digests.append(publish(dat, self.root / "geoip.dat", self.config, report)["sha256"])
        self.old, self.active = digests
        publish_module(b"#!name=Test\n[Rule]\n", self.root)

    def test_real_sigkill_before_commit_all_boundaries(self):
        before = files(self.root)
        for point in ("intent", *crash.NAMES[:-1]):
            with self.subTest(point=point):
                crash.kill_at(self.config, self.old, point)
                self.assertEqual(crash.recover(self.config), {"action": "rollback", "sha256": self.active})
                self.assertEqual(files(self.root), before)
                self.assertEqual(crash.recover(self.config), {"action": "none", "sha256": self.active})

    def test_real_sigkill_after_commit_rolls_forward(self):
        module = crash.rb.output_snapshot(self.config, "module")
        crash.kill_at(self.config, self.old, "latest.json")
        self.assertEqual(crash.recover(self.config), {"action": "roll-forward", "sha256": self.old})
        self.assertEqual(crash.sha256(self.root / "geoip.dat.bak"), self.active)
        self.assertEqual(crash.rb.output_snapshot(self.config, "module"), module)
        self.assertEqual(crash.recover(self.config), {"action": "none", "sha256": self.old})
        self.assertFalse((self.root / crash.PENDING).exists())

    def test_recovery_itself_can_be_killed_and_retried(self):
        before = files(self.root)
        crash.kill_at(self.config, self.old, "version.json")
        pid = os.fork()
        if pid == 0:
            try:
                def checkpoint(name):
                    if name == "geoip.dat":
                        os.kill(os.getpid(), signal.SIGKILL)
                crash.recover(self.config, checkpoint)
            except BaseException:
                os._exit(1)
            os._exit(2)
        _, status = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(status))
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        self.assertEqual(crash.recover(self.config)["action"], "rollback")
        self.assertEqual(files(self.root), before)

    def test_missing_original_backup_restored_as_absence(self):
        (self.root / "geoip.dat.bak").unlink()
        before = files(self.root)
        crash.kill_at(self.config, self.old, "version.json")
        self.assertEqual(crash.recover(self.config)["action"], "rollback")
        self.assertEqual(files(self.root), before)

    def test_corrupt_journal_rejected_before_writes(self):
        crash.kill_at(self.config, self.old, "geoip.dat")
        (self.root / crash.PENDING / "old-1").write_bytes(b"bad")
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "payload hash"):
            crash.recover(self.config)
        self.assertEqual(files(self.root), before)

    def test_unrecognized_endpoint_rejected_before_writes(self):
        crash.kill_at(self.config, self.old, "intent")
        (self.root / "geoip.dat").write_bytes(b"bad")
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "Unrecognized"):
            crash.recover(self.config)
        self.assertEqual(files(self.root), before)

    def test_pending_blocks_new_switch_and_scratch_can_be_retried(self):
        before = files(self.root)
        crash.kill_at(self.config, self.old, "intent")
        (self.root / crash.PENDING / "apply").write_bytes(b"partial")
        with self.assertRaisesRegex(ValueError, "Pending"):
            crash.switch(self.config, self.old)
        self.assertEqual(crash.recover(self.config)["action"], "rollback")
        self.assertEqual(files(self.root), before)

    def test_preparing_and_cleanup_orphans_block_switch_until_recovered(self):
        before = files(self.root)
        for name, action in ((crash.PREPARING, "discard-preparing"),
                             (crash.DONE, "finish-cleanup")):
            path = self.root / name
            path.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "inspect"):
                crash.switch(self.config, self.old)
            self.assertEqual(crash.recover(self.config), {"action": action, "sha256": self.active})
            self.assertFalse(path.exists())
        self.assertEqual(files(self.root), before)

    def test_full_rehearsal_real_kills_source_unchanged(self):
        before = files(self.root)
        result = crash.rehearsal(self.config, self.base, self.old)
        self.assertEqual(result["scope"], "isolated-crash-recovery")
        self.assertEqual([x["action"] for x in result["crashes"]], ["rollback", "roll-forward"])
        self.assertTrue(result["source_unchanged"])
        self.assertTrue(result["module_unchanged"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(files(self.root), before)

    def test_normal_switch_and_noop(self):
        self.assertTrue(crash.switch(self.config, self.old)["changed"])
        before = files(self.root)
        self.assertFalse(crash.switch(self.config, self.old)["changed"])
        self.assertEqual(files(self.root), before)


if __name__ == "__main__":
    unittest.main()
