import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import gzip

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from fetch_bgp import caida_url, sync, rib_origin, normalize_rib


class BGPTests(unittest.TestCase):
    def test_caida_url_allowlist(self):
        url = "https://publicdata.caida.org/datasets/routing/routeviews-prefix2as/2026/12/routeviews-rv2-20261206-1200.pfx2as.gz"
        self.assertEqual(caida_url(url, 4), url)
        for bad in (url.replace("https:", "http:"), url.replace("publicdata.caida.org", "evil.test"), url+"?x=1"):
            with self.assertRaises(ValueError):
                caida_url(bad, 4)
        with self.assertRaises(ValueError):
            caida_url(url, 6)

    def test_sync_family_check_preserves_existing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "ripe-ris-v4.sqlite3"
            out.write_bytes(b"old")
            def fake(url, path):
                path.write_bytes(gzip.compress(b"123\t2001:db8::/32\t5\n"))
            with patch("fetch_bgp.download", side_effect=fake):
                with self.assertRaises(ValueError):
                    sync(root, "ripe-ris", 4, allow_unverified=True)
            self.assertEqual(out.read_bytes(), b"old")

    def test_rib_origin_and_update_rejection(self):
        self.assertEqual(rib_origin("TABLE_DUMP2|1|B|8.8.8.8|1|192.0.2.0/24|1 2 {3,4}|IGP|"), "192.0.2.0/24\t{3,4}\n")
        with self.assertRaises(ValueError):
            rib_origin("BGP4MP|1|A|8.8.8.8|1|192.0.2.0/24|1 2|IGP|")

    def test_rib_dedup_different_origins_kept(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, out = root / "rib.txt", root / "prefix.tsv"
            line = "TABLE_DUMP2|1|B|8.8.8.8|1|192.0.2.0/24|1 2|IGP|\n"
            source.write_text(line + line + line.replace("1 2|", "1 3|"))
            normalize_rib(source, out)
            self.assertEqual(out.read_text().splitlines(), ["192.0.2.0/24\t2", "192.0.2.0/24\t3"])
