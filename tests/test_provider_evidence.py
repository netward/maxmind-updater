"""Provider imports preserve source semantics and never publish routing files."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from import_evidence import import_source


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "source.gz"
        self.out = self.root / "evidence.sqlite3"

    def load(self, source, body, **kwargs):
        self.file.write_bytes(gzip.compress(body.encode()))
        return import_source(source, self.file, self.out, **kwargs)

    def query(self, sql):
        with closing(sqlite3.connect(self.out)) as db:
            return db.execute(sql).fetchall()

    def test_ipinfo_both_families_and_unknown(self):
        text = "network,country_code,asn,as_name,as_domain\n192.0.2.0/24,RU,AS123,Example,example.test\n2001:db8::/32,,AS0,,\n"
        self.file.write_bytes(gzip.compress(text.encode()))
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.assertEqual(import_source("ipinfo-lite", self.file, self.out, digest), 2)
        self.assertEqual(self.query("SELECT family,prefix_length,country,asn FROM evidence"),
                         [(4,24,"RU",123),(6,32,None,None)])
        self.assertEqual(self.query("SELECT checksum_matched,license FROM dataset"),
                         [(1,"CC-BY-SA-4.0")])

    def test_dbip_country_no_asn(self):
        self.load("dbip-country-lite","192.0.2.1,192.0.2.5,NL\n",allow_unverified=True)
        self.assertEqual(self.query("SELECT family,country,asn,prefix_length FROM evidence"),
                         [(4,"NL",None,None)])

    def test_iptoasn_country_not_assumed_geolocation(self):
        self.load("iptoasn","2001:db8::\t2001:db8::ff\t123\tRU\tExample\n",allow_unverified=True)
        self.assertEqual(self.query("SELECT country_semantics FROM dataset"),[("unspecified",)])

    def test_caida_moas_and_as_set_preserved(self):
        self.load("caida-pfx2as","192.0.2.0\t24\t123_456,789\n",allow_unverified=True)
        country, asn, groups = self.query("SELECT country,asn,origin_groups FROM evidence")[0]
        self.assertIsNone(country)
        self.assertIsNone(asn)
        self.assertEqual(json.loads(groups),[[123],[456,789]])

    def test_ris_origin_pairs_and_comments(self):
        self.load("ripe-ris", "% header\n123\t192.0.2.0/24\t10\nAS456\t192.0.2.0/24\t5\n{789,123}\t2001:db8::/32\t20\n% end\n", allow_unverified=True)
        self.assertEqual(self.query("SELECT family,origin_groups FROM evidence"),
                         [(4,"[[123]]"),(4,"[[456]]"),(6,"[[789,123]]")])

    def test_routeviews_observations_preserved(self):
        self.load("routeviews-rib", "192.0.2.0/24\t123\n192.0.2.0/24\t456,789\n", allow_unverified=True)
        self.assertEqual(self.query("SELECT origin_groups FROM evidence"),
                         [("[[123]]",),("[[456,789]]",)])

    def test_checksum_mismatch_or_missing_rejected(self):
        self.file.write_bytes(gzip.compress(b"192.0.2.1,192.0.2.5,NL\n"))
        for expected in (None,"0"*64):
            with self.assertRaises(ValueError):
                import_source("dbip-country-lite",self.file,self.out,expected)
        self.assertFalse(self.out.exists())

    def test_invalid_input_preserves_previous_import(self):
        self.load("dbip-country-lite","192.0.2.1,192.0.2.5,NL\n",allow_unverified=True)
        old = self.out.read_bytes()
        with self.assertRaises(ValueError):
            self.load("dbip-country-lite","192.0.2.5,192.0.2.1,NL\n",
                      allow_unverified=True,replace=True)
        self.assertEqual(self.out.read_bytes(),old)

    def test_empty_and_row_limit_rejected(self):
        for body in ("","192.0.2.1,192.0.2.5,NL\n192.0.2.6,192.0.2.9,NL\n"):
            with self.assertRaises(ValueError):
                self.load("dbip-country-lite",body,allow_unverified=True,max_rows=1)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
