"""Authenticated HTTP projection. Only local synthetic releases are used."""
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import signal
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import publication_authority as authority
import publication_export as export
from test_publication_audit import release, put_json


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "writer/geobase"
        self.root.parent.mkdir(mode=0o700)
        self.root.mkdir(mode=0o700)
        self.out = self.home / "edge"
        put_json(self.root / authority.MARKER, authority.SCHEMA)
        (self.root / authority.MARKER).chmod(0o600)
        self.first = self.pair(b"A")

    def pair(self, label):
        result = []
        for store, latest, name, key, _ in export.STORES:
            digest = release(self.root, label + name.encode("ascii"), key)
            manifest = json.loads((self.root / latest).read_bytes())
            manifest["published_at"] = datetime.now(timezone.utc).isoformat()
            manifest["private-extra"] = "private-canary"
            put_json(self.root / latest, manifest)
            put_json(self.root / store / digest / "manifest.json", manifest)
            if key == "geoip":
                put_json(self.root / "version.json", {"file": name, "sha256": digest,
                                                       "updated_at": manifest["published_at"]})
            result.append(digest)
        return tuple(result)

    def publish(self, pair, **kwargs):
        return export.publish(self.root, self.out, *pair, config={}, **kwargs)

    def test_allowlist_modes_and_same_pair_noop(self):
        (self.root / ".env").write_text("private-canary")
        (self.root / "geoip.dat.bak").write_text("private-canary")
        before = os.umask(0o077)
        try:
            status = self.publish(self.first)
        finally:
            os.umask(before)
        self.assertTrue(status.pop("changed"))
        self.assertEqual(export.inspect(self.out), status)
        self.assertEqual(set(os.listdir(self.out / "current")),
                         {"geoip.dat", "geoip.dat.sha256", "version.json", "latest.json",
                          "module.txt", "module.txt.sha256", "module-latest.json"})
        public = [p for p in self.out.rglob("*") if p.is_file() and p.name != export.OWNER]
        self.assertEqual(len(public), 11)
        for p in public:
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)
            self.assertEqual(p.stat().st_nlink, 1)
            self.assertNotIn(b"private-canary", p.read_bytes())
        pointer = (self.out / "current").lstat().st_ino
        self.assertFalse(self.publish(self.first)["changed"])
        self.assertEqual((self.out / "current").lstat().st_ino, pointer)

    def test_example_allows_only_flat_and_immutable_urls(self):
        template = Path(__file__).resolve().parents[1] / "deploy/nginx/coordinated-geobase.conf.example"
        text = template.read_text()
        flat, immutable = re.findall(r'location ~ "([^"]+)"', text)
        self.publish(self.first)
        for name in os.listdir(self.out / "current"):
            self.assertRegex("/" + name, flat)
        for store, _, name, key, _ in export.STORES:
            digest = self.first[0 if key == "geoip" else 1]
            for suffix in ("", ".sha256"):
                self.assertRegex(f"/{store}/{digest}/{name}{suffix}", immutable)
        for path in ("/.env", "/current/geoip.dat", "/geoip.dat.bak",
                     f"/releases/{self.first[0]}/report.json", "/.mmu-export.json",
                     f"/releases/{self.first[0]}/module.txt", "/module.txt.orig"):
            self.assertNotRegex(path, flat)
            self.assertNotRegex(path, immutable)
        self.assertIn("location / { return 404; }", text)

    def test_pair_switch_preserves_previous_urls(self):
        previous = self.publish(self.first)
        old = [(p, p.read_bytes()) for store, _, _, _, _ in export.STORES
               for p in (self.out / store).glob("*/*")]
        second = self.pair(b"B")
        status = self.publish(second)
        self.assertNotEqual(previous["snapshot"], status["snapshot"])
        self.assertEqual((status["geoip_sha256"], status["module_sha256"]), second)
        self.assertEqual((self.out / "current/geoip.dat").read_bytes(), b"Bgeoip.dat")
        self.assertEqual((self.out / "current/module.txt").read_bytes(), b"Bmodule.txt")
        for p, payload in old:
            self.assertEqual(p.read_bytes(), payload)
        self.assertEqual((Path(previous["current"]) / "geoip.dat").read_bytes(), b"Ageoip.dat")

    def test_unknown_root_and_overlap_rejected(self):
        self.out.mkdir()
        (self.out / "legacy").write_text("leave intact")
        with self.assertRaises(ValueError):
            self.publish(self.first)
        self.assertEqual(os.listdir(self.out), ["legacy"])
        for target in (self.root, self.root.parent / "export", self.home):
            with self.assertRaises(ValueError):
                export.publish(self.root, target, *self.first, config={})
        self.assertFalse((self.root.parent / "export").exists())

    def test_unenrolled_or_stale_pair_or_pending_refused(self):
        for pair in [(self.first[0], "1" * 64), ("1" * 64, self.first[1])]:
            with self.assertRaises((ValueError, FileNotFoundError)):
                self.publish(pair)
        for blocker in (".publication-txn", authority.MODULE_INTENT, ".retention-delete.json"):
            (self.root / blocker).touch()
            with self.assertRaises(ValueError):
                self.publish(self.first)
            (self.root / blocker).unlink()
        (self.root / authority.MARKER).unlink()
        with self.assertRaises(ValueError):
            self.publish(self.first)
        self.assertFalse(self.out.exists())

    def test_drift_never_accepted_as_noop(self):
        self.publish(self.first)
        for item in (self.out / "current/module.txt",
                     self.out / "releases" / self.first[0] / "geoip.dat"):
            data = item.read_bytes()
            item.write_bytes(b"X" * len(data))
            with self.assertRaises(ValueError):
                self.publish(self.first)
            item.write_bytes(data)
        (self.out / "current/.private").touch()
        with self.assertRaises(ValueError):
            self.publish(self.first)

    def test_unexpected_links_refused(self):
        self.publish(self.first)
        item = self.out / "current/module.txt"
        item.unlink()
        item.symlink_to(self.root / "module.txt")
        with self.assertRaises(ValueError):
            self.publish(self.first)
        pointer = self.out / "current"
        pointer.unlink()
        pointer.symlink_to("../writer/geobase")
        with self.assertRaises(ValueError):
            self.publish(self.first)

    def test_source_change_before_switch_retains_previous_pair(self):
        self.publish(self.first)
        second = self.pair(b"B")
        def damage(point):
            if point == "export-before-switch":
                (self.root / "module.txt").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.publish(second, checkpoint=damage)
        self.assertEqual(export.inspect(self.out)["module_sha256"], self.first[1])

    def test_change_in_staged_payload_never_becomes_current(self):
        self.publish(self.first)
        second = self.pair(b"B")
        def damage(point):
            if point == "export-before-switch":
                (self.out / "releases" / second[0] / "geoip.dat").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.publish(second, checkpoint=damage)
        self.assertEqual(export.inspect(self.out)["geoip_sha256"], self.first[0])
        with self.assertRaises(ValueError):
            self.publish(second)

    def test_unpublished_bootstrap_retry_and_root_binding(self):
        def stop(point):
            if point == "export-before-switch":
                raise OSError("injected")
        with self.assertRaisesRegex(OSError, "injected"):
            self.publish(self.first, checkpoint=stop)
        self.assertFalse(self.out.exists())
        self.publish(self.first)
        alternate = self.home / "other/geobase"
        alternate.parent.mkdir(mode=0o700)
        self.root.rename(alternate)
        with self.assertRaisesRegex(ValueError, "enrollment mismatch"):
            export.publish(alternate, self.out, *self.first, config={})

    def test_actual_kill_and_retry_at_each_switch_boundary(self):
        status = self.publish(self.first)
        for n, point in enumerate(("export-geoip", "export-module", "export-snapshot",
                                   "export-before-switch", "export-switched")):
            pair = self.pair(str(n).encode("ascii"))
            def kill(stage):
                if point == stage:
                    os.kill(os.getpid(), signal.SIGKILL)
            pid = os.fork()
            if pid == 0:
                try:
                    self.publish(pair, checkpoint=kill)
                finally:
                    os._exit(5)
            _, code = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(code), -signal.SIGKILL)
            active = export.inspect(self.out)
            if point == "export-switched":
                self.assertEqual((active["geoip_sha256"], active["module_sha256"]), pair)
            else:
                self.assertEqual(active["snapshot"], status["snapshot"])
            status = self.publish(pair)
            self.assertEqual(status["changed"], point != "export-switched")
            self.assertEqual((status["geoip_sha256"], status["module_sha256"]), pair)
