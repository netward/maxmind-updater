from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from contextlib import contextmanager
import zipfile
import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import rpki_snapshot as rs
from rpki_guard import VRPs
from test_routinator_health import status

CONFIG = {"rpki_health": {"enabled": True}, "candidate_build": {"rpki_max_age_hours": 24}}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        now = datetime.now(timezone.utc)
        self.raw = status()
        self.raw.update(now=now.isoformat(),
                        lastUpdateStart=(now - timedelta(minutes=2)).isoformat(),
                        lastUpdateDone=(now - timedelta(minutes=1)).isoformat())
        self.rows = [{"prefix": f"10.{i // 256}.{i % 256}.0/24", "asn": 15169, "maxLength": 24}
                     for i in range(9999)]
        self.rows.append({"prefix": "2001:db8::/32", "asn": 15169, "maxLength": 48})
        self.raw["payload"]["routeOriginsIPv4"]["final"] = 9999
        self.raw["payload"]["routeOriginsIPv6"]["final"] = 1

    def download(self, path):
        path.write_text(json.dumps({"metadata": {"generated": int(
            rs.rh.stamp(self.raw["lastUpdateStart"]).timestamp())}, "roas": self.rows}))
        path.chmod(0o600)

    def capture(self):
        with patch.object(rs.rh, "fetch_status", return_value=self.raw), \
             patch.object(rs, "download_vrps", side_effect=self.download):
            return rs.capture(self.root, CONFIG)

    def test_managed_capture_retries_changed_serial_before_import(self):
        self.raw.update(rrdp={"https://example.net/notification.xml": {"status": 304}}, rsync={})
        changed = dict(self.raw, serial=1)
        running = False

        @contextmanager
        def session(stage):
            nonlocal running
            running = True
            try:
                yield rs.rh.stamp(self.raw["lastUpdateStart"])
            finally:
                running = False

        real_build = rs.build_index
        def build(*args):
            self.assertFalse(running)
            return real_build(*args)

        with patch.object(rs.rh, "fetch_status", side_effect=[self.raw, changed, changed, changed]), \
             patch.object(rs, "download_vrps", side_effect=self.download) as download, \
             patch.object(rs, "build_index", side_effect=build) as index:
            meta = rs.capture(self.root, CONFIG, session=session)
        self.assertEqual(download.call_count, 2)
        self.assertEqual(index.call_count, 1)
        with rs.leased_snapshot(self.root, CONFIG) as (path, current, _, health):
            self.assertEqual(current, meta)
            self.assertEqual(health["serial"], 1)
            self.assertEqual(json.loads((path / "status-before.json").read_text())["serial"], 1)

    def test_managed_capture_exhaustion_preserves_pointer_without_import(self):
        first = self.capture()
        directory = rs.store(self.root)
        pointer = (directory / "current.json").read_bytes()
        self.raw.update(rrdp={"https://example.net/notification.xml": {"status": 304}}, rsync={})
        changed = dict(self.raw, serial=1)
        stopped = False

        @contextmanager
        def session(stage):
            nonlocal stopped
            try:
                yield rs.rh.stamp(self.raw["lastUpdateStart"])
            finally:
                stopped = True

        with patch.object(rs.rh, "fetch_status", side_effect=[self.raw, changed] * 3), \
             patch.object(rs, "download_vrps", side_effect=self.download) as download, \
             patch.object(rs, "build_index") as index:
            with self.assertRaisesRegex(ValueError, "validation changed"):
                rs.capture(self.root, CONFIG, session=session)
        self.assertTrue(stopped)
        self.assertEqual(download.call_count, 3)
        index.assert_not_called()
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        self.assertEqual(sorted(p.name for p in directory.glob("generation-*")), [first["generation"]])

    def test_capture_and_offline_read(self):
        first = self.capture()
        with patch.object(rs.rh, "fetch_status", side_effect=AssertionError("network used")):
            with rs.leased_snapshot(self.root, CONFIG) as (path, meta, vrps, health):
                self.assertEqual(first, meta)
                self.assertEqual(vrps.row_counts, {4: 9999, 6: 1})
                self.assertEqual(health["vrp_sha256"], meta["vrp_sha256"])
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        second = self.capture()
        self.assertNotEqual(first["generation"], second["generation"])
        self.assertEqual(first["vrp_content_sha256"], second["vrp_content_sha256"])
        self.assertEqual(second["previous_counts"]["ipv4"], 9999)

    def test_rejected_health_and_pointer_failure_keep_current(self):
        first = self.capture()
        directory = rs.store(self.root)
        pointer = (directory / "current.json").read_bytes()
        self.raw["tals"]["arin"]["vrpsFinal"] = 1
        with self.assertRaisesRegex(ValueError, "regression"):
            self.capture()
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        self.raw["tals"]["arin"]["vrpsFinal"] = status()["tals"]["arin"]["vrpsFinal"]
        with patch.object(rs.os, "replace", side_effect=OSError("pointer failure")):
            with self.assertRaisesRegex(OSError, "pointer failure"):
                self.capture()
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        with rs.leased_snapshot(self.root, CONFIG) as (_, current, _, _):
            self.assertEqual(current, first)

    def test_corruption_and_expiration_fail_closed(self):
        first = self.capture()
        directory = rs.store(self.root)
        future = rs.rh.stamp(first["expires_at"]) + timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "expired"):
            rs.current(directory, CONFIG, now=future)
        old = rs.current(directory, CONFIG, require_fresh=False, now=future)
        try:
            self.assertEqual(old[1], first)
        finally:
            old[2].close()
        path = directory / first["generation"] / "vrps.json"
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            rs.current(directory, CONFIG)

    def test_corrupted_disk_index_rejected(self):
        first = self.capture()
        path = rs.store(self.root) / first["generation"] / "vrps.sqlite3"
        with path.open("ab") as handle:
            handle.write(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            with rs.leased_snapshot(self.root, CONFIG):
                self.fail("unexpected acceptance")

    def test_content_digest_is_semantic(self):
        rows = [{"prefix": "8.8.8.0/24", "asn": "AS15169", "maxLength": 26},
                {"prefix": "2001:db8::/32", "asn": 15169, "maxLength": 48}]
        a = VRPs(rows, 1, "a")
        b = VRPs(list(reversed(rows)) + [dict(rows[0], maxLength=24)], 2, "b")
        c = VRPs([dict(rows[0], maxLength=25), rows[1]], 3, "c")
        self.assertEqual(rs.content_digest(a), rs.content_digest(b))
        self.assertNotEqual(rs.content_digest(a), rs.content_digest(c))

    def test_retention_dry_run_and_apply_keep_current_newest_and_pinned(self):
        generations = [self.capture() for _ in range(5)]
        directory = rs.store(self.root)
        now = datetime.now(timezone.utc) + timedelta(days=3)
        pin = generations[0]["generation"]
        expected = generations[1]["generation"]
        pointer = (directory / "current.json").read_bytes()
        plan = rs.prune(self.root, CONFIG, keep_last=3, protect=[pin], now=now)
        self.assertEqual(plan["targets"], [expected])
        self.assertTrue((directory / expected).is_dir())
        result = rs.prune(self.root, CONFIG, dry_run=False, keep_last=3, protect=[pin], now=now)
        self.assertEqual(result["targets"], [expected])
        self.assertFalse((directory / expected).exists())
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        self.assertTrue((directory / pin).exists())
        with rs.leased_snapshot(self.root, CONFIG) as (_, current, _, _):
            self.assertEqual(current, generations[-1])

    def test_retention_prepared_archive_protects_old_generation(self):
        first, second, third = [self.capture() for _ in range(3)]
        data = b"test"
        names = ("geoip-baseline.dat", "geoip-candidate.dat", "candidate-report.json")
        meta = {"schema_version": 1, "prepared_mode": "candidate",
                "rpki_snapshot": first,
                "files": {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                          for name in names}}
        archive = self.root / "prepared-publication.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("metadata.json", json.dumps(meta))
            for name in names:
                z.writestr(name, data)
        archive.chmod(0o600)
        now = datetime.now(timezone.utc) + timedelta(days=3)
        plan = rs.prune(self.root, CONFIG, keep_last=2, now=now)
        self.assertEqual(plan["targets"], [])
        self.assertIn(first["generation"], plan["protected"])

    def test_retention_corruption_unknown_entries_and_lease_fail_closed(self):
        first, second, third = [self.capture() for _ in range(3)]
        directory = rs.store(self.root)
        now = datetime.now(timezone.utc) + timedelta(days=3)
        with rs.leased_snapshot(self.root, CONFIG):
            with self.assertRaises(BlockingIOError):
                rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now)
        orphan = directory / ".capture-interrupted"
        orphan.mkdir()
        with self.assertRaisesRegex(ValueError, "Unknown or incomplete"):
            rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now)
        orphan.rmdir()
        path = directory / first["generation"] / "vrps.json"
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now)
        self.assertTrue(path.exists())

    def test_retention_interrupted_deletion_can_resume_explicitly(self):
        first, second, third = [self.capture() for _ in range(3)]
        directory = rs.store(self.root)
        now = datetime.now(timezone.utc) + timedelta(days=3)
        name = first["generation"]
        quarantine = directory / (".prune-" + name)
        pointer = (directory / "current.json").read_bytes()
        def interrupted(path):
            self.assertEqual(path, quarantine)
            (path / "vrps.json").unlink()
            raise OSError("interrupted deletion")
        with patch.object(rs.shutil, "rmtree", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now)
        self.assertFalse((directory / name).exists())
        self.assertTrue(quarantine.is_dir())
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        with rs.leased_snapshot(self.root, CONFIG) as (_, current, _, _):
            self.assertEqual(current, third)
        with self.assertRaisesRegex(ValueError, "Interrupted retention"):
            rs.prune(self.root, CONFIG, keep_last=2, now=now)
        plan = rs.prune(self.root, CONFIG, keep_last=2, now=now, resume_prune=True)
        self.assertEqual(plan["resume_targets"], [name])
        self.assertTrue(quarantine.exists())
        with self.assertRaisesRegex(ValueError, "protected RPKI generation missing"):
            rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now,
                     resume_prune=True, protect=[name])
        self.assertTrue(quarantine.exists())
        rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now, resume_prune=True)
        self.assertFalse(quarantine.exists())
        self.assertEqual((directory / "current.json").read_bytes(), pointer)

    def test_retention_resume_rejects_unsafe_quarantine(self):
        first, second, third = [self.capture() for _ in range(3)]
        directory = rs.store(self.root)
        now = datetime.now(timezone.utc) + timedelta(days=3)
        name = first["generation"]
        quarantine = directory / (".prune-" + name)
        (directory / name).rename(quarantine)
        path = quarantine / "vrps.json"
        path.unlink()
        path.symlink_to(directory / third["generation"] / "vrps.json")
        with self.assertRaisesRegex(ValueError, "Unsafe quarantine payload"):
            rs.prune(self.root, CONFIG, dry_run=False, keep_last=2, now=now,
                     resume_prune=True)
        self.assertTrue(quarantine.exists())
        self.assertTrue(path.is_symlink())
        self.assertTrue((directory / third["generation"] / "vrps.json").is_file())

    def test_retention_young_snapshots_and_invalid_settings(self):
        first, second, third = [self.capture() for _ in range(3)]
        self.assertEqual(rs.prune(self.root, CONFIG, keep_last=2)["targets"], [])
        for kwargs in ({"keep_last": 1}, {"min_age_hours": 24}, {"protect": ["missing"]}):
            with self.assertRaises(ValueError):
                rs.prune(self.root, CONFIG, **kwargs)

    def test_writer_cannot_run_during_read_lease(self):
        self.capture()
        with rs.leased_snapshot(self.root, CONFIG):
            with self.assertRaises(BlockingIOError):
                self.capture()


if __name__ == "__main__":
    unittest.main()
