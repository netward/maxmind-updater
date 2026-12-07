import gzip
import contextlib
import io
import hashlib
import json
from pathlib import Path
import os
import sqlite3
import subprocess
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import fetch_providers as fp


class FetchProvidersTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.body = gzip.compress(b"network,country_code,asn,as_name,as_domain\n192.0.2.0/24,RU,AS123,Example,example.test\n2001:db8::/32,NL,AS456,Example,example.test\n")
        self.digest = hashlib.sha256(self.body).hexdigest()
        self.calls = []
        p = patch("fetch_providers.shutil.disk_usage", return_value=SimpleNamespace(free=10*1024**3))
        p.start()
        self.addCleanup(p.stop)

    def fake(self, url, token, dest, limit, follow=False):
        self.calls.append(url)
        if url.endswith("/checksums"):
            dest.write_text(json.dumps({"checksums": {"sha256": self.digest}}))
        else:
            dest.write_bytes(self.body)

    def test_check_only(self):
        with patch("fetch_providers.fetch", side_effect=self.fake):
            self.assertEqual(fp.sync_ipinfo(self.root, True), "checked")
        self.assertEqual(self.calls, [fp.IPINFO + "/checksums"])
        self.assertFalse((self.root / "ipinfo.sqlite3").exists())

    def test_sync_then_skip(self):
        with patch("fetch_providers.fetch", side_effect=self.fake):
            self.assertEqual(fp.sync_ipinfo(self.root), "updated")
            self.assertEqual(fp.sync_ipinfo(self.root), "unchanged")
        self.assertEqual(self.calls, [fp.IPINFO + "/checksums", fp.IPINFO, fp.IPINFO + "/checksums"])
        with closing(sqlite3.connect(self.root / "ipinfo.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 2)

    def test_progress_reports_stages_without_secrets(self):
        output = io.StringIO()
        with patch("fetch_providers.fetch", side_effect=self.fake), \
             patch.dict(os.environ, {"IPINFO_TOKEN": "private-token-for-test"}), \
             contextlib.redirect_stdout(output):
            fp.sync_ipinfo(self.root)
        log = output.getvalue()
        for stage in ("fetching source checksum", "downloading database", "verifying SHA256",
                      "reading records", "building address index", "building ASN index",
                      "committing SQLite transaction", "hashing database",
                      "committing private database"):
            self.assertIn(stage, log)
        self.assertNotIn("private-token-for-test", log)

    def test_changed_hash_and_bad_download_preserve_database(self):
        with patch("fetch_providers.fetch", side_effect=self.fake):
            fp.sync_ipinfo(self.root)
            original = (self.root / "ipinfo.sqlite3").read_bytes()
            self.digest = "0"*64
            with self.assertRaisesRegex(fp.ProviderError, "SHA256 mismatch"):
                fp.sync_ipinfo(self.root)
        self.assertEqual((self.root / "ipinfo.sqlite3").read_bytes(), original)

    def test_corrupt_database_forces_reimport(self):
        with patch("fetch_providers.fetch", side_effect=self.fake):
            fp.sync_ipinfo(self.root)
            (self.root / "ipinfo.sqlite3").write_bytes(b"corrupt")
            self.assertEqual(fp.sync_ipinfo(self.root), "updated")
        self.assertEqual(self.calls.count(fp.IPINFO), 2)

    def test_low_disk_stops_before_payload(self):
        with patch("fetch_providers.fetch", side_effect=self.fake), \
             patch("fetch_providers.shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(fp.ProviderError, "Insufficient disk"):
                fp.sync_ipinfo(self.root)
        self.assertEqual(self.calls, [fp.IPINFO + "/checksums"])

    def test_token_not_in_argv_or_child_environment(self):
        dest = self.root / "response"
        dest.write_text("{}")
        with patch.dict(os.environ, {"IPINFO_TOKEN": "secret-test-token", "TWOIP_TOKEN": "another-secret"}):
            with patch("fetch_providers.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"200")) as run:
                fp.fetch(fp.IPINFO, "IPINFO_TOKEN", dest, 1000, True)
                args, kwargs = run.call_args
                self.assertNotIn("secret-test-token", str(args))
                self.assertNotIn("IPINFO_TOKEN", kwargs["env"])
                self.assertNotIn("TWOIP_TOKEN", kwargs["env"])
                self.assertIn(b"secret-test-token", kwargs["input"])

    def test_http_failure_does_not_expose_raw_response(self):
        with patch.dict(os.environ, {"TWOIP_TOKEN": "secret"}), \
             patch("fetch_providers.subprocess.run", return_value=SimpleNamespace(returncode=22, stdout=b"429")):
            with self.assertRaisesRegex(fp.ProviderError, "HTTP 429"):
                fp.fetch(fp.TWOIP, "TWOIP_TOKEN", self.root / "r", 1000)

    def test_transport_failure_classification(self):
        for code, status, expected in (
                (6, b"000", fp.ProviderUnavailable),
                (7, b"000", fp.ProviderUnavailable),
                (28, b"000", fp.ProviderUnavailable),
                (22, b"429", fp.ProviderUnavailable),
                (22, b"503", fp.ProviderUnavailable),
                (22, b"401", fp.ProviderError),
                (22, b"403", fp.ProviderError),
                (23, b"200", fp.ProviderError),
                (60, b"000", fp.ProviderError)):
            with self.subTest(code=code, status=status), \
                 patch.dict(os.environ, {"IPINFO_TOKEN": "secret"}), \
                 patch.object(fp.subprocess, "run",
                              return_value=SimpleNamespace(returncode=code, stdout=status)):
                with self.assertRaises(fp.ProviderError) as caught:
                    fp.fetch(fp.IPINFO + "/checksums", "IPINFO_TOKEN", self.root / "r", 1000)
                self.assertIs(type(caught.exception), expected)
                self.assertNotIn("secret", str(caught.exception))

    def test_subprocess_timeout_local_error_and_cancel(self):
        for error, expected in (
                (subprocess.TimeoutExpired(["curl"], 40), fp.ProviderUnavailable),
                (OSError("disk"), fp.ProviderError),
                (InterruptedError("cancelled"), InterruptedError)):
            with self.subTest(error=type(error).__name__), \
                 patch.dict(os.environ, {"IPINFO_TOKEN": "secret"}), \
                 patch.object(fp.subprocess, "run", side_effect=error):
                with self.assertRaises(expected) as caught:
                    fp.fetch(fp.IPINFO + "/checksums", "IPINFO_TOKEN", self.root / "r", 1000)
                self.assertIs(type(caught.exception), expected)

    def test_twoip_ip_and_asn_summary(self):
        def fake(url, token, dest, limit):
            obj = ({"ip":"8.8.8.8","code":"US","asn":{"id":"15169"}} if "/asn/" not in url
                   else {"id":"15169","prefixes":["8.8.8.0/24","2001:4860::/32","8.8.8.0/24"]})
            dest.write_text(json.dumps(obj))
        with patch("fetch_providers.fetch", side_effect=fake):
            self.assertEqual(fp.lookup_twoip("ip","8.8.8.8",self.root)["asn"],15169)
            result = fp.lookup_twoip("asn","AS15169",self.root)
            self.assertEqual((result["ipv4_prefixes"],result["ipv6_prefixes"]),(1,1))
        self.assertFalse(list(self.root.iterdir()))

    def test_twoip_mismatch_and_private_ip(self):
        with self.assertRaises(ValueError):
            fp.normalize_twoip("asn","15169",{"id":"123","prefixes":["8.8.8.0/24"]})
        with patch("fetch_providers.fetch") as fetch:
            with self.assertRaises(ValueError):
                fp.lookup_twoip("ip","127.0.0.1",self.root)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
