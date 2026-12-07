import importlib.util
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("rpki_client_probe", Path(__file__).resolve().parents[1] / "server/providers/rpki_client_probe.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class NativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        self.tals = sorted(probe.TALS)
        self.data = {"metadata": {"buildtime": "2026-12-06T23:59:00Z",
                    "tals": 5, "invalidtals": 0, "uniquevrps": 5,
                    "talfiles": ["/etc/tals/" + t + ".tal" for t in self.tals]},
                     "roas": [{"asn": 64496, "prefix": "2001:db8::/32" if i == 0 else "192.0.2.0/24",
                               "maxLength": 48 if i == 0 else 24,
                               "ta": t, "expires": int(self.now.timestamp()) + 3600}
                              for i, t in enumerate(self.tals)]}

    def report(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "json"
            p.write_text(json.dumps(self.data))
            return probe.inspect(p, self.now)

    def test_native_export(self):
        result = self.report()
        self.assertTrue(all(result["checks"].values()))
        self.assertEqual(result["families"], {6: 1, 4: 4})

    def test_failed_tal(self):
        self.data["metadata"]["invalidtals"] = 1
        self.assertFalse(self.report()["checks"]["five_valid_tals"])

    def test_expired(self):
        self.data["roas"][0]["expires"] = int(self.now.timestamp())
        self.assertFalse(self.report()["checks"]["no_expired_vrps"])

    def test_wrong_count(self):
        self.data["metadata"]["uniquevrps"] = 6
        self.assertFalse(self.report()["checks"]["count_matches"])

    def test_invalid_length(self):
        self.data["roas"][0]["maxLength"] = 129
        with self.assertRaises(ValueError):
            self.report()

    def test_unknown_tal(self):
        self.data["roas"][0]["ta"] = "test"
        with self.assertRaises(ValueError):
            self.report()


if __name__ == "__main__":
    unittest.main()
