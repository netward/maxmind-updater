import ipaddress
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from rpki_sqlite import build, Index
from rpki_client_probe import inspect, JSONError


class DiskIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "json"
        self.dest = self.root / "index.sqlite3"
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        self.expiry = int(self.now.timestamp()) + 3600
        self.tals = ["afrinic", "apnic", "arin", "lacnic", "ripe"]
        self.data = {"metadata": {"buildtime": "2026-12-06T23:59:00Z",
                    "tals": 5, "invalidtals": 0, "uniquevrps": 5,
                    "talfiles": ["/etc/tals/" + t + ".tal" for t in self.tals]},
                    "roas": [{"asn": 64496+i, "prefix": "2001:db8::/32" if i == 0 else
                             f"192.0.{i}.0/24", "maxLength": 48 if i == 0 else 25,
                             "ta": t, "expires": self.expiry}
                             for i, t in enumerate(self.tals)],
                    "aspas": [{"ignored": [1,2,3]}]}
        self.write()

    def write(self):
        self.source.write_text(json.dumps(self.data))

    def test_build_and_lookup(self):
        report = build(self.source, self.dest, self.now)
        self.assertEqual(report["rows"], 5)
        self.assertEqual(report["valid_until"], self.expiry)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        idx = Index(self.dest)
        self.addCleanup(idx.close)
        for prefix, asn, status in (
            ("2001:db8:1::/48", 64496, "valid"),
            ("2001:db8:1::/49", 64496, "invalid"),
            ("192.0.1.0/25", 64497, "valid"),
            ("192.0.1.0/25", 64500, "invalid"),
            ("198.51.100.0/24", 64496, "notfound")):
            net = ipaddress.ip_network(prefix)
            self.assertEqual(idx.validate(net.version, int(net.network_address),
                                          net.prefixlen, asn, self.now), status)
        with self.assertRaises(ValueError):
            idx.validate(4, 0, 0, 64496, self.now + timedelta(hours=1))

    def test_failed_checks_leave_no_index(self):
        self.data["metadata"]["invalidtals"] = 1
        self.write()
        with self.assertRaises(ValueError):
            build(self.source, self.dest, self.now)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".vrps-*")))

    def test_no_overwrite(self):
        build(self.source, self.dest, self.now)
        before = self.dest.read_bytes()
        with self.assertRaises(FileExistsError):
            build(self.source, self.dest, self.now)
        self.assertEqual(self.dest.read_bytes(), before)

    def test_truncated_json(self):
        self.source.write_bytes(self.source.read_bytes()[:-1])
        with self.assertRaises(JSONError):
            build(self.source, self.dest, self.now)
        self.assertFalse(self.dest.exists())

    def test_metadata_after_rows(self):
        self.source.write_text(json.dumps({"roas": self.data["roas"],
                                           "metadata": self.data["metadata"]}))
        self.assertEqual(inspect(self.source, self.now)["rows"], 5)

    def test_stale(self):
        self.data["metadata"]["buildtime"] = "2026-12-05T00:00:00Z"
        self.write()
        with self.assertRaises(ValueError):
            build(self.source, self.dest, self.now)

    def test_duplicate_top_field(self):
        self.source.write_text(self.source.read_text()[:-1] + ', "roas": []}')
        with self.assertRaises(ValueError):
            inspect(self.source, self.now)

    def test_digest(self):
        import hashlib
        self.assertEqual(inspect(self.source, self.now)["sha256"],
                         hashlib.sha256(self.source.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
