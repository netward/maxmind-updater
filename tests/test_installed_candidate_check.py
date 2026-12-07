import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile


spec = importlib.util.spec_from_file_location(
    "check_installed_candidate",
    Path(__file__).resolve().parents[1] / "scripts/check-installed-candidate.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


def record(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class InstalledCandidateCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root, self.public = root / "private", root / "public"
        self.root.mkdir()
        self.public.mkdir()
        self.channel = self.root / "publication"
        self.channel.mkdir()
        self.baseline, self.candidate = b"baseline", b"expanded candidate"
        self.old, self.new = record(self.baseline), record(self.candidate)
        report = json.dumps({"baseline_sha256": self.old["sha256"],
                             "candidate_sha256": self.new["sha256"],
                             "rpki": {"vrp_sha256": "a" * 64}}).encode()
        files = {"geoip-baseline.dat": self.baseline, "geoip-candidate.dat": self.candidate,
                 "candidate-report.json": report}
        meta = {"schema_version": 1, "prepared_mode": "candidate",
                "files": {name: record(data) for name, data in files.items()},
                "rpki_health": {"vrp_sha256": "a" * 64},
                "rpki_snapshot": {"vrp_sha256": "a" * 64}}
        archive = self.root / "prepared-publication.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
            z.writestr("metadata.json", json.dumps(meta))
        self.sha = record(archive.read_bytes())["sha256"]
        (self.public / "geoip.dat").write_bytes(self.baseline)
        (self.public / "latest.json").write_text(json.dumps({"sha256": self.old["sha256"]}))
        self.activate(self.baseline, self.old)

    def activate(self, data, rec):
        manifest = {"sha256": rec["sha256"], "size_bytes": rec["size"]}
        release = self.channel / "releases" / rec["sha256"]
        release.mkdir(parents=True, exist_ok=True)
        (release / "geoip.dat").write_bytes(data)
        (release / "manifest.json").write_text(json.dumps(manifest))
        (self.channel / "geoip.dat").write_bytes(data)
        (self.channel / "latest.json").write_text(json.dumps(manifest))

    def test_before_and_after(self):
        self.assertEqual(checker.check(self.root, self.public, self.sha, "before")["active_sha256"],
                         self.old["sha256"])
        self.activate(self.candidate, self.new)
        (self.channel / "baseline-pin.json").write_text(json.dumps(
            {"schema_version": 1, "sha256": self.old["sha256"]}))
        (self.channel / "geoip.dat.bak").write_bytes(self.baseline)
        self.assertEqual(checker.check(self.root, self.public, self.sha, "after")["active_sha256"],
                         self.new["sha256"])
        (self.channel / "geoip.dat.bak").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "rollback"):
            checker.check(self.root, self.public, self.sha, "after")

    def test_changed_archive_and_public_rejected(self):
        with self.assertRaisesRegex(ValueError, "archive changed"):
            checker.check(self.root, self.public, "0" * 64, "before")
        (self.public / "geoip.dat").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Public DAT"):
            checker.check(self.root, self.public, self.sha, "before")

    def test_missing_pin_rejected_after(self):
        self.activate(self.candidate, self.new)
        with self.assertRaisesRegex(ValueError, "regular file"):
            checker.check(self.root, self.public, self.sha, "after")
