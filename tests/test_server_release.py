"""Offline server release tests. No MaxMind credentials or network needed."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from geobase_release import inspect_dat, publish, ReleaseError


def v(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(num, data):
    return v(num * 8 + 2) + v(len(data)) + data


def group(tag, addr=b"\x08\x08\x08\x08", prefix=32):
    cidr = field(1, addr) + v(16) + v(prefix)
    entry = field(1, tag.encode()) + field(2, cidr)
    return field(1, entry)


class ServerReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dat = self.root / "built.dat"
        self.dat.write_bytes(group("google") + group("private", b"\x0a\x00\x00\x00", 8))
        self.report = self.root / "report.json"
        self.report.write_text(json.dumps({"google": {"cidr_count": 1}}))
        self.output = self.root / "geobase/geoip.dat"
        self.config = {
            "groups": {"google": {"names": ["Google"]}},
            "build": {"include_private": True, "preserve_builtin_geoip": False, "required_geoip_tags": []},
        }

    def test_packed_address_validation_equivalence(self):
        import ipaddress
        import random
        from geobase_release import _validate_cidr
        rng = random.Random(217)
        for size in (4, 16):
            for address in (bytes(size), bytes([255]) * size,
                            *(rng.randbytes(size) for _ in range(32))):
                self.assertEqual(len(ipaddress.ip_address(address).packed), size)
                for prefix in (0, 1, size * 8 - 1, size * 8):
                    _validate_cidr(field(1, address) + v(16) + v(prefix))
                with self.assertRaises(ReleaseError):
                    _validate_cidr(field(1, address) + v(16) + v(size * 8 + 1))
        for size in (0, 1, 3, 5, 15, 17):
            with self.assertRaises(ReleaseError):
                _validate_cidr(field(1, bytes(size)) + v(16) + v(0))
        with self.assertRaises(ReleaseError):
            _validate_cidr(field(1, bytes(4)))
        with self.assertRaises(ReleaseError):
            _validate_cidr(v(16) + v(0))

    def test_proto_parses_tags_and_prefixes(self):
        self.assertEqual(inspect_dat(self.dat), {"google": 1, "private": 1})

    def test_publish_atomic_pointer_and_legacy_files(self):
        result = publish(self.dat, self.output, self.config, self.report)
        checksum = hashlib.sha256(self.dat.read_bytes()).hexdigest()
        self.assertEqual(result["sha256"], checksum)
        self.assertEqual(self.output.read_bytes(), self.dat.read_bytes())
        self.assertEqual((self.root / "geobase/geoip.dat.sha256").read_text().strip(), checksum)
        self.assertEqual(json.loads((self.root / "geobase/latest.json").read_text())["sha256"], checksum)
        release = self.root / "geobase/releases" / checksum
        self.assertEqual((release / "geoip.dat").read_bytes(), self.dat.read_bytes())
        self.assertEqual((release / "manifest.json").is_file(), True)
        self.assertEqual((release / "report.json").is_file(), True)

    def test_identical_release_is_reusable(self):
        publish(self.dat, self.output, self.config, self.report)
        first = (self.root / "geobase/latest.json").read_text()
        publish(self.dat, self.output, self.config, self.report)
        self.assertEqual((self.root / "geobase/latest.json").read_text(), first)

    def test_rejected_publish_preserves_old_file_and_pointer(self):
        publish(self.dat, self.output, self.config, self.report)
        old = self.output.read_bytes()
        pointer = (self.root / "geobase/latest.json").read_bytes()
        self.dat.write_bytes(group("other"))
        with self.assertRaises(ReleaseError):
            publish(self.dat, self.output, self.config, self.report)
        self.assertEqual(self.output.read_bytes(), old)
        self.assertEqual((self.root / "geobase/latest.json").read_bytes(), pointer)

    def test_rejects_empty_or_malformed_dat(self):
        for bad in (b"", b"not a protobuf", b"\x0a\xff"):
            self.dat.write_bytes(bad)
            with self.assertRaises(ReleaseError):
                publish(self.dat, self.output, self.config, self.report)

    def test_rejects_invalid_prefix(self):
        self.dat.write_bytes(group("google", prefix=44))
        with self.assertRaises(ReleaseError):
            publish(self.dat, self.output, self.config, self.report)

    def test_rejects_missing_private_when_requested(self):
        self.dat.write_bytes(group("google"))
        with self.assertRaises(ReleaseError):
            publish(self.dat, self.output, self.config, self.report)

    def test_rejects_empty_generation_report(self):
        self.report.write_text(json.dumps({"google": {"cidr_count": 0}}))
        with self.assertRaises(ReleaseError):
            publish(self.dat, self.output, self.config, self.report)

    def test_rejects_strong_group_regression(self):
        publish(self.dat, self.output, self.config, self.report)
        self.report.write_text(json.dumps({"google": {"cidr_count": 1}}))
        latest = self.root / "geobase/latest.json"
        pointer = json.loads(latest.read_text())
        pointer["groups"]["google"] = 100
        latest.write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ReleaseError, "shrank"):
            publish(self.dat, self.output, self.config, self.report)

    def test_existing_release_cannot_be_overwritten(self):
        publish(self.dat, self.output, self.config, self.report)
        checksum = hashlib.sha256(self.dat.read_bytes()).hexdigest()
        (self.root / "geobase/releases" / checksum / "geoip.dat").write_bytes(b"tamper")
        with self.assertRaisesRegex(ReleaseError, "hash mismatch"):
            publish(self.dat, self.output, self.config, self.report)

    def test_legacy_backup_updated_on_new_version(self):
        publish(self.dat, self.output, self.config, self.report)
        old = self.output.read_bytes()
        self.dat.write_bytes(group("google", b"\x01\x01\x01\x01") + group("private", b"\x0a\x00\x00\x00", 8))
        publish(self.dat, self.output, self.config, self.report)
        self.assertEqual(self.output.with_name("geoip.dat.bak").read_bytes(), old)

    def test_full_country_mode_requires_substantial_country_coverage(self):
        self.config["build"]["country_source"] = "maxmind"
        self.dat.write_bytes(
            group("us") + group("cn") +
            group("google") + group("private", b"\x0a\x00\x00\x00", 8)
        )
        with self.assertRaisesRegex(ReleaseError, "country tags"):
            publish(self.dat, self.output, self.config, self.report)

    def test_missing_required_country_blocks_publish(self):
        self.config["build"]["required_geoip_tags"] = ["us"]
        with self.assertRaisesRegex(ReleaseError, "us"):
            publish(self.dat, self.output, self.config, self.report)


if __name__ == "__main__":
    unittest.main()
