from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import sqlite3

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import sync_providers as sp

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CONFIG = {"provider_sync": {"enabled": True, "allow_unverified_bgp": True}}
URLS = {f: sp.CAIDA + sp.FOLDERS[f] + "/2026/12/routeviews-" + sp.COLLECTORS[f] +
        "-20261205-1200.pfx2as.gz" for f in (4, 6)}


def log(family, days):
    return "# Format: 1\n" + "\n".join(
        f"{i} 1796600000 2026/12/routeviews-{sp.COLLECTORS[family]}-202612{day:02d}-1200.pfx2as.gz"
        for i, day in enumerate(days, 1))


class SyncTests(unittest.TestCase):
    def test_disabled_no_io(self):
        with patch.object(sp, "store") as store:
            self.assertIsNone(sp.refresh(Path("/unused"), {}))
            store.assert_not_called()

    def test_strict_settings(self):
        for value in (None, [], {"enabled": "false"}, {"allow_unverified_bgp": 1},
                      {"caida_max_age_days": True}, {"caida_max_age_days": 0},
                      {"unexpected": True}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sp.settings({"provider_sync": value})
        with patch.object(sp, "store") as store, self.assertRaises(ValueError):
            sp.refresh(Path("/unused"), {"provider_sync": {"enabled": True}})
        store.assert_not_called()

    def test_latest_common_date(self):
        with patch.object(sp, "creation_log", side_effect=lambda f, _: log(f, [5, 6, 8] if f == 4 else [4, 5])):
            self.assertEqual(sp.discover(Path("/unused"), 7, NOW), URLS)

    def test_stale_future_or_different_dates(self):
        with patch.object(sp, "creation_log", side_effect=lambda f, _: log(f, [5] if f == 4 else [6, 8])):
            with self.assertRaisesRegex(ValueError, "No recent common"):
                sp.discover(Path("/unused"), 7, NOW)
        self.assertEqual(sp.caida_entries(log(4, [1, 8]), 4, NOW, 2), {})

    def test_bad_path_and_format(self):
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            sp.caida_entries("1 1796600000 2026/11/routeviews-rv2-20261205-1200.pfx2as.gz", 4, NOW, 7)
        with self.assertRaises(ValueError):
            sp.caida_entries("not a log", 4, NOW, 7)
        self.assertEqual(sp.caida_entries("1 1796600000 ../../routeviews-rv2-20261205-1200.pfx2as.gz", 4, NOW, 7), {})

    def test_generation_commit_failure_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            version = 0

            def ipinfo(data):
                (data / "ipinfo.sqlite3").write_text(f"ipinfo-{version}")
                (data / "ipinfo-state.json").write_text("{}")

            def bgp(data, source, family, **kwargs):
                (data / f"{source}-v{family}.sqlite3").write_text(f"{source}-{family}-{version}")

            def inspect(path, source, family, url, previous):
                return {"source": source, "rows": 1000000, "family": family,
                        "url": url, "database_sha256": sp.checksum(path)}

            with patch.object(sp, "discover", return_value=URLS), \
                 patch.object(sp, "sync_ipinfo", side_effect=ipinfo), \
                 patch.object(sp.fetch_bgp, "sync", side_effect=bgp) as fetch, \
                 patch.object(sp, "inspect_database", side_effect=inspect), \
                 patch.object(sp.shutil, "disk_usage", return_value=type("Disk", (), {"free": 100 * 1024**3})()):
                first = sp.refresh(root, CONFIG)
                pointer = (root / "provider-snapshots/current.json").read_bytes()
                self.assertEqual(sp.active_evidence(root), first)
                self.assertEqual(fetch.call_count, 4)
                old = {name: (first / name).read_bytes() for name in sp.FILES}
                version = 1

                def fail(data, source, family, **kwargs):
                    if source == "ripe-ris" and family == 6:
                        raise ValueError("simulated failure")
                    bgp(data, source, family, **kwargs)

                fetch.side_effect = fail
                with self.assertRaisesRegex(ValueError, "simulated failure"):
                    sp.refresh(root, CONFIG)
                self.assertEqual((root / "provider-snapshots/current.json").read_bytes(), pointer)
                self.assertEqual(sp.active_evidence(root), first)
                self.assertEqual({name: (first / name).read_bytes() for name in sp.FILES}, old)
                self.assertEqual(len(list((root / "provider-snapshots").glob("generation-*"))), 1)
                fetch.side_effect = bgp
                second = sp.refresh(root, CONFIG)
                self.assertNotEqual(first, second)
                self.assertEqual(sp.active_evidence(root), second)
                self.assertEqual({name: (first / name).read_bytes() for name in sp.FILES}, old)
                (second / "ipinfo.sqlite3").write_text("corrupt")
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    sp.active_evidence(root)

    def test_bad_pointer_and_missing_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "No synchronized"):
                sp.active_evidence(root)
            directory = sp.store(root)
            sp.write_json(directory / "current.json", {"schema_version": 1, "generation": "../escape"})
            with self.assertRaisesRegex(ValueError, "Invalid provider generation"):
                sp.active_evidence(root)

    def test_integrity_row_and_family_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE dataset(source,input_sha256,checksum_matched,imported_at,row_count,schema_version)")
                db.execute("INSERT INTO dataset VALUES (?,?,?,?,?,?)", ("ripe-ris", "a"*64, 0, "now", 10000, 1))
                db.execute("CREATE TABLE evidence(family)")
                db.executemany("INSERT INTO evidence VALUES (?)", [(6,)]*10000)
            self.assertEqual(sp.inspect_database(path, "ripe-ris", 6, URLS[6])["rows"], 10000)
            with self.assertRaisesRegex(ValueError, "families"):
                sp.inspect_database(path, "ripe-ris", 4, URLS[4])
            with self.assertRaisesRegex(ValueError, "small"):
                sp.inspect_database(path, "ripe-ris", 6, URLS[6], {"rows": 20001})
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM evidence")
            with self.assertRaisesRegex(ValueError, "row count"):
                sp.inspect_database(path, "ripe-ris", 6, URLS[6])

    def test_credentials_not_in_caida_child_environment(self):
        with patch.dict(sp.os.environ, {"IPINFO_TOKEN": "secret", "TWOIP_TOKEN": "secret2"}):
            self.assertNotIn("IPINFO_TOKEN", sp.clean_env())
            self.assertNotIn("TWOIP_TOKEN", sp.clean_env())


if __name__ == "__main__":
    unittest.main()
