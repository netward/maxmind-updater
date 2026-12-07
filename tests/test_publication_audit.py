"""Read-only preflight tests; synthetic bytes are not a semantic DAT test."""
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest

AUDIT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/audit-publication.py"))["audit"]


def put_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def release(root, payload, kind="geoip", active=True):
    store, latest, name = ("releases", "latest.json", "geoip.dat") if kind == "geoip" else ("module-releases", "module-latest.json", "module.txt")
    digest = hashlib.sha256(payload).hexdigest()
    directory = root / store / digest
    directory.mkdir(parents=True)
    manifest = {"schema_version": 1, "version": digest, "sha256": digest,
                "size_bytes": len(payload), "published_at": "test",
                "files": {kind: f"{store}/{digest}/{name}", "sha256": f"{store}/{digest}/{name}.sha256"}}
    (directory / name).write_bytes(payload)
    (directory / (name + ".sha256")).write_text(digest + "\n")
    put_json(directory / "manifest.json", manifest)
    if kind == "geoip":
        put_json(directory / "report.json", {})
    if active:
        (root / name).write_bytes(payload)
        (root / (name + ".sha256")).write_text(digest + "\n")
        put_json(root / latest, manifest)
        if kind == "geoip":
            put_json(root / "version.json", {"file": name, "sha256": digest, "updated_at": "test"})
    return digest


class PublicationAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.public = self.root / "public"
        self.private = self.root / "private"
        self.channel = self.private / "publication"
        self.public.mkdir()
        self.channel.mkdir(parents=True)
        self.config = {"paths": {"output_geoip_path": str(self.public / "geoip.dat")}, "build": {}}
        self.baseline = release(self.public, b"baseline")
        release(self.public, b"module", "module")
        self.candidate = release(self.channel, b"candidate")
        self.pin = release(self.channel, b"baseline", active=False)
        put_json(self.channel / "baseline-pin.json", {"schema_version": 1, "sha256": self.pin})
        archive = self.private / "prepared-publication.zip"
        archive.write_bytes(b"synthetic archive")
        self.state = {"status": "ok", "stage": "complete", "mode": "candidate", "run_id": "test",
                      "active_sha256": self.candidate, "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        put_json(self.private / "cycle-state.json", self.state)

    def test_inventory_preserves_all_files(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = AUDIT(self.config, self.private)
        self.assertEqual(result["public_geoip_sha256"], self.baseline)
        self.assertEqual(result["private_geoip_sha256"], self.candidate)
        self.assertTrue(result["private_baseline_matches_public"])
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_new_public_baseline_is_reported_not_rejected(self):
        new = release(self.public, b"new baseline")
        result = AUDIT(self.config, self.private)
        self.assertEqual(result["public_geoip_sha256"], new)
        self.assertFalse(result["private_baseline_matches_public"])

    def test_corrupt_pinned_payload_rejected(self):
        (self.channel / "releases" / self.pin / "geoip.dat").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            AUDIT(self.config, self.private)

    def test_corrupt_module_rejected(self):
        (self.public / "module.txt").write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            AUDIT(self.config, self.private)

    def test_incomplete_cycle_rejected(self):
        self.state["status"] = "running"
        put_json(self.private / "cycle-state.json", self.state)
        with self.assertRaises(ValueError):
            AUDIT(self.config, self.private)

    def test_archive_mismatch_rejected(self):
        (self.private / "prepared-publication.zip").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            AUDIT(self.config, self.private)

    def test_overlap_rejected(self):
        with self.assertRaises(ValueError):
            AUDIT(self.config, self.public)


if __name__ == "__main__":
    unittest.main()
