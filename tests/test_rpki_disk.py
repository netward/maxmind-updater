from datetime import datetime, timezone, timedelta
from pathlib import Path
import ipaddress
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import rpki_disk as rd
import rpki_snapshot as rs
import rpki_pipeline as pipeline
from rpki_guard import VRPs


class DiskVRPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "json"
        self.dest = self.root / "index.sqlite3"
        self.now = datetime.now(timezone.utc)
        self.rows = [{"prefix": f"10.{i//256}.{i%256}.0/24", "asn": "AS15169",
                      "maxLength": 24, "ta": "arin"} for i in range(9998)]
        self.rows += [{"prefix": "2001:db8::/32", "asn": 15169, "maxLength": 48},
                      {"prefix": "10.0.0.0/24", "asn": 15169, "maxLength": 26}]
        self.generated = int(self.now.timestamp())

    def write(self):
        self.source.write_text(json.dumps({"metadata": {"generated": self.generated},
                                           "roas": self.rows}))

    def test_equivalent_to_memory_index(self):
        self.write()
        report = rd.build(self.source, self.dest, now=self.now)
        idx = rd.DiskVRPs(self.dest)
        self.addCleanup(idx.close)
        old = VRPs(self.rows, self.generated, report["sha256"])
        self.assertEqual(idx.row_counts, old.row_counts)
        self.assertEqual(idx.generated, old.generated)
        self.assertEqual(rs.content_digest(idx), rs.content_digest(old))
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        for prefix, asn in (("10.0.0.0/26",15169), ("10.0.0.0/27",15169),
                            ("10.0.0.0/26",15170), ("2001:db8:1::/48",15169),
                            ("2001:db8:1::/49",15169), ("198.51.100.0/24",15169)):
            net = ipaddress.ip_network(prefix)
            args = (net.version, int(net.network_address), net.prefixlen, asn)
            self.assertEqual(idx.validate(*args), old.validate(*args))

    def test_truncated_export_and_old_file_not_replaced(self):
        self.write()
        rd.build(self.source, self.dest, now=self.now)
        before = self.dest.read_bytes()
        with self.assertRaises(FileExistsError):
            rd.build(self.source, self.dest, now=self.now)
        self.assertEqual(before, self.dest.read_bytes())
        other = self.root / "other.sqlite3"
        self.source.write_bytes(self.source.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            rd.build(self.source, other, now=self.now)
        self.assertFalse(other.exists())
        self.assertFalse(list(self.root.glob(".vrp-index-*")))

    def test_stale_and_duplicate_fields(self):
        self.generated -= 48*3600
        self.write()
        with self.assertRaises(ValueError):
            rd.build(self.source, self.dest, now=self.now)
        self.generated = int(self.now.timestamp())
        self.write()
        self.source.write_text(self.source.read_text()[:-1] + ', "roas":[]}')
        with self.assertRaises(ValueError):
            rd.build(self.source, self.dest, now=self.now)
        self.assertFalse(self.dest.exists())


class PipelineTests(unittest.TestCase):
    config = {"candidate_build": {"rpki_source": "routinator_snapshot"}}

    def test_refresh_precedes_prepare(self):
        calls = []
        with patch.object(pipeline.rl, "assert_idle", side_effect=lambda: calls.append("idle")), \
             patch.object(pipeline.rs, "capture", side_effect=lambda *a, **k: calls.append("capture")), \
             patch.object(pipeline.sp, "prepare", side_effect=lambda *a: calls.append(a[-1])):
            pipeline.prepare(Path("/base"), Path("/root"), self.config, "candidate", 1800)
        self.assertEqual(calls, ["idle", "capture", "idle", "candidate"])

    def test_failed_refresh_auto_fallback_only_when_idle(self):
        with patch.object(pipeline.rl, "assert_idle"), \
             patch.object(pipeline.rs, "capture", side_effect=ValueError("rejected")), \
             patch.object(pipeline.sp, "prepare") as prep:
            pipeline.prepare(Path("/base"), Path("/root"), self.config, "auto", 1800)
            self.assertEqual(prep.call_args.args[-1], "maxmind")
            prep.reset_mock()
            with self.assertRaises(ValueError):
                pipeline.prepare(Path("/base"), Path("/root"), self.config, "candidate", 1800)
            prep.assert_not_called()
        with patch.object(pipeline.rl, "assert_idle", side_effect=[None, ValueError("running")]), \
             patch.object(pipeline.rs, "capture", side_effect=ValueError("cleanup failed")), \
             patch.object(pipeline.sp, "prepare") as prep:
            with self.assertRaisesRegex(ValueError, "running"):
                pipeline.prepare(Path("/base"), Path("/root"), self.config, "auto", 1800)
            prep.assert_not_called()
