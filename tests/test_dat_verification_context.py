"""Scope caches only successful parsing of freshly read identical DAT bytes."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_server_release as fixture
import geobase_release as release


class DatVerificationContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dat = self.root / "a.dat"
        self.copy = self.root / "b.dat"
        self.dat.write_bytes(fixture.group("google"))
        self.copy.write_bytes(self.dat.read_bytes())
        self.report = self.root / "report.json"
        self.report.write_text('{"google":{"cidr_count":1}}')
        self.config = {"groups": {"google": {}}, "build": {
            "country_source": "none", "include_private": False}}

    def test_identical_bytes_across_paths_and_nested_scope(self):
        with release.dat_verification_scope() as stats:
            result = release.inspect_dat(self.dat)
            result["google"] = 99
            with release.dat_verification_scope() as nested:
                self.assertIs(stats, nested)
                self.assertEqual(release.inspect_dat(self.copy), {"google": 1})
            self.assertEqual((stats["calls"], stats["parses"], stats["hits"]), (2, 1, 1))
        with release.dat_verification_scope() as fresh:
            release.inspect_dat(self.dat)
            self.assertEqual(fresh["parses"], 1)

    def test_same_size_and_mtime_changed_bytes_are_reparsed(self):
        before = self.dat.stat()
        with release.dat_verification_scope() as stats:
            release.inspect_dat(self.dat)
            self.dat.write_bytes(fixture.group("google", prefix=44))
            self.assertEqual(self.dat.stat().st_size, before.st_size)
            os.utime(self.dat, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaises(release.ReleaseError):
                release.inspect_dat(self.dat)
            with self.assertRaises(release.ReleaseError):
                release.inspect_dat(self.dat)
            self.assertEqual((stats["parses"], stats["hits"]), (3, 0))

    def test_report_config_and_previous_manifest_are_not_cached(self):
        with release.dat_verification_scope() as stats:
            release.validate_build(self.dat, self.config, self.report)
            self.report.write_text('{"google":{"cidr_count":0}}')
            with self.assertRaisesRegex(release.ReleaseError, "Empty ASN"):
                release.validate_build(self.dat, self.config, self.report)
            self.report.write_text('{"google":{"cidr_count":1}}')
            with self.assertRaisesRegex(release.ReleaseError, "shrank"):
                release.validate_build(self.dat, self.config, self.report,
                                       {"groups": {"google": 100}})
            self.config["build"]["required_geoip_tags"] = ["us"]
            with self.assertRaisesRegex(release.ReleaseError, "us"):
                release.validate_build(self.dat, self.config, self.report)
            self.assertEqual((stats["parses"], stats["hits"]), (1, 3))

    def test_uncached_control_inherits_disable_in_nested_scope(self):
        with release.dat_verification_scope(reuse=False) as stats:
            release.inspect_dat(self.dat)
            with release.dat_verification_scope():
                release.inspect_dat(self.copy)
            self.assertEqual((stats["calls"], stats["parses"], stats["hits"]), (2, 2, 0))

    def test_fork_identity_cannot_reuse_parent_cache(self):
        with release.dat_verification_scope() as parent:
            release.inspect_dat(self.dat)
            with patch.object(release.os, "getpid", return_value=os.getpid() + 1):
                with release.dat_verification_scope() as child:
                    release.inspect_dat(self.copy)
                    self.assertIsNot(child, parent)
                    self.assertEqual((child["parses"], child["hits"]), (1, 0))
            self.assertEqual((parent["parses"], parent["hits"]), (1, 0))

    def test_scope_is_reset_after_exception_and_unscoped_is_uncached(self):
        with self.assertRaises(RuntimeError):
            with release.dat_verification_scope():
                release.inspect_dat(self.dat)
                raise RuntimeError("abort")
        with patch.object(release, "_inspect_dat_bytes", wraps=release._inspect_dat_bytes) as parse:
            release.inspect_dat(self.dat)
            release.inspect_dat(self.copy)
            self.assertEqual(parse.call_count, 2)

    def test_cache_size_bounded(self):
        with release.dat_verification_scope() as stats:
            release.inspect_dat(self.dat)
            for i in range(release._DAT_CACHE_LIMIT):
                self.copy.write_bytes(fixture.group("google", bytes((1, 2, 3, i))))
                release.inspect_dat(self.copy)
            release.inspect_dat(self.dat)
            self.assertEqual(stats["hits"], 0)
            self.assertEqual(stats["parses"], release._DAT_CACHE_LIMIT + 2)
