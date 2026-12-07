#!/usr/bin/env python3
"""Exercise offline candidate activation and automatic fallback in private channels.

No converter, validator refresh, network fetch, or production installation.
Run against the exact Python sources and configuration used for preparation.
"""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import yaml
import staged_publication as sp
import private_publication as pp
import rpki_lifecycle as rl


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_active(root, expected):
    channel = root / "publication"
    manifest = json.loads((channel / "latest.json").read_text())
    require(manifest["sha256"] == expected, "Unexpected active manifest digest")
    release = channel / "releases" / expected
    require(pp.sha256(channel / "geoip.dat") == expected, "Flat DAT differs")
    require(pp.sha256(release / "geoip.dat") == expected, "Immutable DAT differs")
    require(json.loads((release / "manifest.json").read_text()) == manifest,
            "Immutable release manifest differs")
    return manifest


def run(base, root, config, *, already_active=False, expected_archive=None):
    root = pp.private_root(root)
    require(config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot",
            "This acceptance test requires offline snapshots")
    rl.assert_idle()
    archive = sp.archive_target(root)
    original_hash = pp.sha256(archive)
    if already_active:
        require(expected_archive is not None, "Already-active acceptance requires reviewed archive SHA256")
    if expected_archive is not None:
        require(original_hash == expected_archive, "Prepared archive changed")
    with sp.open_archive(archive) as (z, meta):
        require(meta["prepared_mode"] == "candidate", "Expected prepared candidate")
        require(meta["inputs"] == sp.inputs(base, config), "Prepared inputs changed")
        candidate = meta["files"][sp.NAMES["candidate"]]["sha256"]
        baseline = meta["files"][sp.NAMES["maxmind"]]["sha256"]
        report = json.loads(z.read("candidate-report.json"))
    print(json.dumps({"archive_sha256": original_hash,
                      "prepared_at": meta["prepared_at"],
                      "baseline_sha256": baseline, "candidate_sha256": candidate,
                      "rpki": report["rpki"],
                      "group_coverage": {tag: report["coverage"][tag] for tag in config["groups"]}},
                     indent=2), flush=True)
    start = time.monotonic()
    if not already_active:
        sp.activate(base, root, config, "candidate")
    active = verify_active(root, candidate)
    channel = root / "publication"
    pin = json.loads((channel / "baseline-pin.json").read_text())
    require(pin["sha256"] == baseline, "Candidate activation did not pin the staged baseline")
    require(pp.sha256(channel / "releases" / baseline / "geoip.dat") == baseline,
            "Pinned baseline differs from prepared DAT")
    print("Staged MaxMind baseline pinned without switching active candidate", flush=True)
    print(f"{'Existing candidate verified' if already_active else 'Candidate activation verified'}: {time.monotonic()-start:.3f}s", flush=True)
    rl.assert_idle()

    # Simulate unavailable evidence in a separate channel with an already
    # active candidate. The original provider stores and publication are intact.
    fallback = Path(tempfile.mkdtemp(prefix="offline-fallback-", dir=root.parent))
    print(f"Isolated fallback root: {fallback}", flush=True)
    source = root / "publication"
    require(not any(p.is_symlink() for p in source.rglob("*")), "Unsafe publication tree")
    shutil.copytree(source, fallback / "publication")
    shutil.copy2(archive, fallback / sp.ARCHIVE)
    require(pp.sha256(fallback / sp.ARCHIVE) == original_hash, "Copied archive differs")
    verify_active(fallback, candidate)
    before = (fallback / "publication/latest.json").read_bytes()
    try:
        sp.activate(base, fallback, config, "candidate")
    except ValueError as exc:
        require(str(exc) == "Prepared provider generation changed or expired",
                f"Unexpected strict rejection: {exc}")
        print(f"Strict candidate rejected as expected: {exc}", flush=True)
    else:
        raise ValueError("Strict activation accepted missing provider evidence")
    require((fallback / "publication/latest.json").read_bytes() == before,
            "Strict rejection changed manifest")
    verify_active(fallback, candidate)
    start = time.monotonic()
    sp.activate(base, fallback, config, "auto")
    verify_active(fallback, baseline)
    pin = json.loads((fallback / "publication/baseline-pin.json").read_text())
    require(pin["sha256"] == baseline, "Baseline pin differs")
    require(pp.sha256(fallback / "publication/geoip.dat.bak") == candidate, "Fallback backup differs")
    require(pp.sha256(fallback / sp.ARCHIVE) == original_hash, "Fallback archive changed")
    print(f"Automatic fallback verified: {time.monotonic()-start:.3f}s", flush=True)
    require(verify_active(root, candidate) == active, "Original candidate channel changed")
    require(pp.sha256(archive) == original_hash, "Original prepared archive changed")
    rl.assert_idle()
    print("Offline activation/fallback acceptance: PASS", flush=True)
    return fallback


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--already-active", action="store_true",
                        help="Verify original active candidate without reactivating it")
    parser.add_argument("--archive-sha256", help="Independently reviewed archive digest")
    args = parser.parse_args()
    base, root = args.base.resolve(), args.root
    if root.is_symlink() or not root.is_dir():
        parser.error("Use an existing isolated candidate root")
    if base == root.resolve() or base in root.resolve().parents or root.resolve() in base.parents:
        parser.error("Use separate MaxMind and candidate roots")
    try:
        with pp.LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((base / "config.yaml").read_text())
            run(base, root, config, already_active=args.already_active,
                expected_archive=args.archive_sha256)
    except sp.ERRORS as exc:
        parser.exit(1, f"Offline acceptance failed: {exc}\n")


if __name__ == "__main__":
    main()
