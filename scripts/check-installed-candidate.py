#!/usr/bin/env python3
"""Read-only acceptance of a specific prepared private release, before/after activation."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import zipfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(stream):
    h = hashlib.sha256()
    size = 0
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(block)
        size += len(block)
    return {"sha256": h.hexdigest(), "size": size}


def file_record(path):
    require(path.is_file() and not path.is_symlink(), f"Not a regular file: {path}")
    with path.open("rb") as stream:
        return digest(stream)


def read_json(path):
    require(path.is_file() and not path.is_symlink(), f"Not a regular file: {path}")
    require(path.stat().st_size <= 4 * 1024**2, f"Oversized JSON: {path}")
    return json.loads(path.read_bytes())


def check(root, public, archive_sha, phase):
    require(re.fullmatch(r"[a-f0-9]{64}", archive_sha), "Invalid expected archive SHA256")
    require(phase in ("before", "after"), "Invalid phase")
    require(root.resolve() != public.resolve() and
            root.resolve() not in public.resolve().parents and
            public.resolve() not in root.resolve().parents, "Overlapping stores")
    archive = root / "prepared-publication.zip"
    require(file_record(archive)["sha256"] == archive_sha, "Prepared archive changed")
    payloads = {"geoip-baseline.dat", "geoip-candidate.dat", "candidate-report.json"}
    with zipfile.ZipFile(archive) as z:
        require(sorted(z.namelist()) == sorted(payloads | {"metadata.json"}), "Unexpected archive entries")
        require(z.getinfo("metadata.json").file_size <= 128 * 1024, "Oversized metadata")
        meta = json.loads(z.read("metadata.json"))
        require(meta["schema_version"] == 1 and meta["prepared_mode"] == "candidate", "Not a candidate slot")
        require(set(meta["files"]) == payloads, "Unexpected metadata entries")
        for name in sorted(payloads):
            record = meta["files"][name]
            limit = (4 if name.endswith(".json") else 512) * 1024**2
            require(0 < z.getinfo(name).file_size == record["size"] <= limit, f"Invalid payload size: {name}")
            with z.open(name) as stream:
                require(digest(stream) == record, f"Payload mismatch: {name}")
        report = json.loads(z.read("candidate-report.json"))
    baseline, candidate = (meta["files"][name] for name in ("geoip-baseline.dat", "geoip-candidate.dat"))
    require(baseline["sha256"] != candidate["sha256"], "Acceptance needs a distinct candidate")
    require(report["baseline_sha256"] == baseline["sha256"] and
            report["candidate_sha256"] == candidate["sha256"], "Report DAT digest mismatch")
    require(report["rpki"]["vrp_sha256"] == meta["rpki_health"]["vrp_sha256"] ==
            meta["rpki_snapshot"]["vrp_sha256"], "RPKI provenance mismatch")
    require(file_record(public / "geoip.dat") == baseline, "Public DAT differs from reviewed baseline")
    require(read_json(public / "latest.json")["sha256"] == baseline["sha256"], "Public manifest mismatch")
    channel = root / "publication"
    active = baseline if phase == "before" else candidate
    require(file_record(channel / "geoip.dat") == active, "Private active DAT mismatch")
    manifest = read_json(channel / "latest.json")
    require(manifest["sha256"] == active["sha256"] and manifest["size_bytes"] == active["size"],
            "Private active manifest mismatch")
    release = channel / "releases" / active["sha256"]
    require(file_record(release / "geoip.dat") == active, "Private immutable release mismatch")
    require(read_json(release / "manifest.json") == manifest, "Private immutable manifest mismatch")
    if phase == "after":
        pin = read_json(channel / "baseline-pin.json")
        require(pin == {"schema_version": 1, "sha256": baseline["sha256"]}, "Baseline pin mismatch")
        require(file_record(channel / "releases" / baseline["sha256"] / "geoip.dat") == baseline,
                "Pinned baseline DAT mismatch")
        require(file_record(channel / "geoip.dat.bak") == baseline, "Private rollback DAT mismatch")
    return {"phase": phase, "archive_sha256": archive_sha, "active_sha256": active["sha256"],
            "baseline_sha256": baseline["sha256"], "candidate_sha256": candidate["sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--public", type=Path, default=Path("/opt/maxmind-updater/geobase"))
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--phase", choices=("before", "after"), required=True)
    args = parser.parse_args()
    try:
        # Same lock as cooperating writers; never run inside an updater lock.
        with Path("/run/lock/maxmind-updater.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = check(args.root, args.public, args.archive_sha256, args.phase)
        print(json.dumps(result, indent=2))
        print("Installed private candidate acceptance: PASS")
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Acceptance rejected: {exc}\n")


if __name__ == "__main__":
    main()
