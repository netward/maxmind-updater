from datetime import datetime, timedelta, timezone
from pathlib import Path
import ipaddress
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import sync_providers as sp
import fetch_bgp as bgp
import managed_candidate as mc
from rpki_guard import VRPs, load_vrps
from build_candidate import route_records, effective_routes

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CONFIG = {"provider_sync": {"enabled": True, "allow_unverified_bgp": True},
          "provider_maintenance": {"retention_enabled": True, "keep_last": 2}}
URLS = {f: sp.CAIDA + sp.FOLDERS[f] + "/2026/12/routeviews-" + sp.COLLECTORS[f] +
        "-20261205-1200.pfx2as.gz" for f in (4, 6)}


def manifest(stamp):
    return {"schema_version": 1, "checked_at": stamp.isoformat(),
            "files": {name: {"url": URLS[family] if source == "caida-pfx2as" else "unused"}
                      for name, (source, family) in sp.FILES.items()}}


def make_generation(root, n, stamp, activate=False):
    path = root / ("generation-" + f"{n:032x}")
    path.mkdir(mode=0o700)
    m = manifest(stamp)
    for name in sp.FILES:
        (path / name).write_text(name)
        m["files"][name]["database_sha256"] = sp.checksum(path / name)
    sp.write_json(path / "manifest.json", m)
    os.utime(path, (stamp.timestamp(), stamp.timestamp()))
    if activate:
        sp.write_json(root / "current.json", {"schema_version": 1, "generation": path.name,
                                               "manifest_sha256": sp.checksum(path / "manifest.json")})
    return path


class MaintenanceTests(unittest.TestCase):
    def test_freshness_limits(self):
        self.assertEqual(sp.freshness(manifest(NOW - timedelta(hours=36)), CONFIG, NOW), [])
        self.assertTrue(sp.freshness(manifest(NOW - timedelta(hours=37)), CONFIG, NOW))
        self.assertTrue(sp.freshness(manifest(NOW + timedelta(seconds=1)), CONFIG, NOW))
        later = NOW + timedelta(days=8)
        self.assertEqual(len(sp.freshness(manifest(later), CONFIG, later)), 2)

    def test_strict_settings(self):
        for value in (None, {"keep_last": True}, {"retention_enabled": 1},
                      {"min_age_hours": 47}, {"candidate_cache": "true"},
                      {"max_checked_age_hours": 0}):
            with self.assertRaises(ValueError):
                sp.maintenance_settings({"provider_maintenance": value})

    def test_lease_blocks_prune_and_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = sp.store(Path(tmp))
            with sp.generation_lock(directory, shared=True):
                with sp.generation_lock(directory, shared=True):
                    with self.assertRaises(BlockingIOError):
                        with sp.generation_lock(directory):
                            self.fail("exclusive lock acquired")
            with sp.generation_lock(directory):
                with self.assertRaises(BlockingIOError):
                    with sp.generation_lock(directory, shared=True):
                        self.fail("shared lock acquired")

    def test_retention_protects_active_recent_and_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = sp.store(Path(tmp))
            active = make_generation(directory, 1, NOW - timedelta(days=9), True)
            old = make_generation(directory, 2, NOW - timedelta(days=8))
            middle = make_generation(directory, 3, NOW - timedelta(hours=50))
            recent = make_generation(directory, 4, NOW - timedelta(hours=1))
            latest = make_generation(directory, 5, NOW)
            unknown = directory / "manual"
            unknown.mkdir()
            with sp.generation_lock(directory):
                self.assertEqual(set(sp.retention(directory, CONFIG, True, NOW)), {old, middle})
                self.assertTrue(old.exists())
                sp.retention(directory, CONFIG, False, NOW)
            self.assertFalse(old.exists())
            self.assertFalse(middle.exists())
            self.assertTrue(all(p.exists() for p in (active, recent, latest, unknown)))

    def test_retention_rejects_unknown_file_before_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = sp.store(Path(tmp))
            make_generation(directory, 1, NOW, True)
            old = make_generation(directory, 2, NOW - timedelta(days=9))
            other = make_generation(directory, 3, NOW - timedelta(days=8))
            (other / "unexpected").write_text("do not remove")
            with self.assertRaises(ValueError):
                sp.retention(directory, CONFIG, False, NOW)
            self.assertTrue(old.exists())

    def test_health_failure_preserves_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = sp.store(Path(tmp))
            active = make_generation(directory, 1, NOW, True)
            with self.assertRaises(ValueError):
                with sp.tracked_refresh(directory):
                    raise ValueError("secret example")
            health = sp.read_json(directory / "health.json")
            self.assertEqual(health["status"], "failed")
            self.assertNotIn("secret", json.dumps(health))
            self.assertEqual(sp.current_generation(directory)[0], active)

    def test_bgp_cache_content_and_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "old.sqlite3"
            old.write_bytes(b"old db")
            payload = root / "payload"
            payload.write_bytes(b"compressed")
            meta = {"source": "ripe-ris", "family": 4,
                    "input_sha256": sp.checksum(payload), "database_sha256": sp.checksum(old),
                    "checksum_matched": False, "importer_sha256": bgp.importer_fingerprint()}
            with patch.object(bgp, "download", side_effect=lambda u,p: p.write_bytes(payload.read_bytes())), \
                 patch.object(bgp, "import_source", side_effect=ValueError("reimport")) as importer:
                bgp.sync(root, "ripe-ris", 4, allow_unverified=True, previous=old, previous_meta=meta)
                importer.assert_not_called()
                self.assertEqual((root / "ripe-ris-v4.sqlite3").read_bytes(), old.read_bytes())
                payload.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "reimport"):
                    bgp.sync(root, "ripe-ris", 4, allow_unverified=True, previous=old, previous_meta=meta)
                payload.write_bytes(b"compressed")
                meta["importer_sha256"] = "old code"
                with self.assertRaisesRegex(ValueError, "reimport"):
                    bgp.sync(root, "ripe-ris", 4, allow_unverified=True, previous=old, previous_meta=meta)

    def test_candidate_cache_checks_all_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "run-test" / "candidate"
            bundle.mkdir(parents=True)
            for name in ("geoip-baseline.dat", "geoip-candidate.dat", "candidate-report.json"):
                (bundle / name).write_text(name)
            mc.save_cache(root, "key", bundle)
            self.assertEqual(mc.cached_bundle(root, "key"), bundle)
            self.assertIsNone(mc.cached_bundle(root, "different"))
            (bundle / "geoip-candidate.dat").write_text("corrupt")
            self.assertIsNone(mc.cached_bundle(root, "key"))

    def test_candidate_fingerprint_covers_evidence_config_and_vrps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = root / "geoip"
            builder.write_text("builder")
            for name in sp.FILES:
                (root / name).write_text(name)
            with patch.object(mc, "snapshot_hashes", return_value={"asn": "hash"}):
                key = mc.fingerprint(root, {}, {}, root, builder, None)
                self.assertNotEqual(key, mc.fingerprint(root, {"x": True}, {}, root, builder, None))
                self.assertNotEqual(key, mc.fingerprint(root, {}, {}, root, builder, VRPs([], 0, "digest")))
                (root / "ipinfo.sqlite3").write_text("changed")
                self.assertNotEqual(key, mc.fingerprint(root, {}, {}, root, builder, None))


class RPKITests(unittest.TestCase):
    def setUp(self):
        self.vrps = VRPs([
            {"prefix": "8.0.0.0/8", "maxLength": 24, "asn": "AS15169"},
            {"prefix": "8.8.0.0/16", "maxLength": 24, "asn": "AS13335"},
            {"prefix": "2001:4860::/32", "maxLength": 48, "asn": "AS15169"},
            {"prefix": "9.0.0.0/8", "maxLength": 24, "asn": "AS0"},
        ], 0, "hash")

    def check(self, prefix, asn, status):
        net = ipaddress.ip_network(prefix)
        self.assertEqual(self.vrps.validate(net.version, int(net.network_address), net.prefixlen, asn), status)

    def test_origin_and_max_length(self):
        self.check("8.8.8.0/24", 15169, "valid")
        self.check("8.8.8.0/24", 13335, "valid")
        self.check("8.8.8.0/24", 1, "invalid")
        self.check("8.8.8.0/25", 15169, "invalid")
        self.check("2001:4860:1::/48", 15169, "valid")
        self.check("2001:4860:1::/49", 15169, "invalid")
        self.check("1.1.1.0/24", 13335, "notfound")
        self.check("9.1.1.0/24", 15169, "invalid")

    def test_invalid_more_specific_masks_valid_parent(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE evidence(family,ip_start,ip_end,prefix_length,origin_groups)")
        for prefix in ("8.8.0.0/16", "8.8.8.0/25"):
            n = ipaddress.ip_network(prefix)
            db.execute("INSERT INTO evidence VALUES (?,?,?,?,?)",
                       (4,n.network_address.packed,n.broadcast_address.packed,n.prefixlen,"[[15169]]"))
        rows = list(effective_routes(route_records(db, 4, self.vrps, "reject_invalid")))
        n = ipaddress.ip_network("8.8.8.0/25")
        self.assertIn((int(n.network_address), int(n.broadcast_address), None), rows)

    def test_notfound_policy(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE evidence(family,ip_start,ip_end,prefix_length,origin_groups)")
        n = ipaddress.ip_network("1.1.1.0/24")
        db.execute("INSERT INTO evidence VALUES (?,?,?,?,?)",
                   (4,n.network_address.packed,n.broadcast_address.packed,n.prefixlen,"[[13335]]"))
        self.assertEqual(list(route_records(db, 4, self.vrps, "reject_invalid"))[0][2], 13335)
        self.assertIsNone(list(route_records(db, 4, self.vrps, "require_valid"))[0][2])

    def test_stale_and_partial_export_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vrps.json"
            path.write_text(json.dumps({"metadata": {"generated": int(NOW.timestamp())-90000}, "roas": []}))
            with self.assertRaisesRegex(ValueError, "Stale"):
                load_vrps(path, 24, NOW)
            path.write_text(json.dumps({"metadata": {"generated": int(NOW.timestamp())}, "roas": []}))
            with self.assertRaisesRegex(ValueError, "count"):
                load_vrps(path, 24, NOW)


if __name__ == "__main__":
    unittest.main()
