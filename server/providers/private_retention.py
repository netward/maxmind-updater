#!/usr/bin/env python3
"""Conservative cleanup of private candidate bundles and publication releases."""
from contextlib import ExitStack
from pathlib import Path
import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
import time
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml
from fetch_providers import private_dir
from geobase_release import sha256
from release_retention import validate_manifest, read_json
from sync_providers import write_json, fsync_dir

RUN = re.compile(r"run-[a-zA-Z0-9_]+")
DIGEST = re.compile(r"[0-9a-f]{64}")
BUNDLE_FILES = {"geoip-baseline.dat", "geoip-candidate.dat", "candidate-report.json"}
RELEASE_FILES = {"geoip.dat", "geoip.dat.sha256", "manifest.json", "report.json"}


def options(config, key, default):
    value = config.get(key, {})
    if not isinstance(value, dict) or set(value) - {"enabled", "keep_last", "min_age_hours"}:
        raise ValueError(f"Invalid {key} options")
    enabled, keep, age = value.get("enabled", False), value.get("keep_last", default), value.get("min_age_hours", 48)
    if type(enabled) is not bool or type(keep) is not int or not 1 <= keep <= 100 or type(age) is not int or age < 48:
        raise ValueError(f"Invalid {key} settings")
    return enabled, keep, age


def exists(path):
    return path.exists() or path.is_symlink()


def exact_layout(path, expected):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError(f"Unsafe directory: {path}")
    if {p.name for p in path.iterdir()} != expected:
        raise ValueError(f"Unexpected directory contents: {path}")


def regular(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f"Unsafe file: {path}")
    return st


def digest(path):
    regular(path)
    return sha256(path)


def candidate_record(path):
    exact_layout(path, {".candidate.lock", "candidate"})
    regular(path / ".candidate.lock")
    bundle = path / "candidate"
    exact_layout(bundle, BUNDLE_FILES)
    hashes = {name: digest(bundle / name) for name in BUNDLE_FILES}
    report = read_json(bundle / "candidate-report.json")
    if (report.get("schema_version") != 1
            or report.get("policy") != "missing-maxmind-asn-dual-bgp-private"
            or report.get("baseline_sha256") != hashes["geoip-baseline.dat"]
            or report.get("candidate_sha256") != hashes["geoip-candidate.dat"]):
        raise ValueError(f"Invalid candidate report: {path}")
    age = max(p.lstat().st_mtime_ns for p in [path, bundle, path / ".candidate.lock",
                                               *(bundle / n for n in BUNDLE_FILES)])
    return age, hashes


def release_record(path):
    exact_layout(path, RELEASE_FILES)
    for name in RELEASE_FILES:
        regular(path / name)
    manifest = validate_manifest(path / "manifest.json", "releases", "geoip.dat", "geoip", path.name)
    if (digest(path / "geoip.dat") != path.name
            or (path / "geoip.dat").stat().st_size != manifest["size_bytes"]
            or (path / "geoip.dat.sha256").read_bytes() != (path.name + "\n").encode()):
        raise ValueError(f"Invalid private release: {path}")
    age = max(p.lstat().st_mtime_ns for p in [path, *(path / n for n in RELEASE_FILES)])
    return age, manifest


def pin_baseline(root, digest_value):
    """Pin an explicitly selected MaxMind release, never infer from active DAT."""
    if not isinstance(digest_value, str) or not DIGEST.fullmatch(digest_value):
        raise ValueError("Invalid baseline SHA256")
    channel = root / "publication"
    private_dir(channel)
    releases = channel / "releases"
    if not stat.S_ISDIR(releases.lstat().st_mode):
        raise ValueError("Unsafe release store")
    release_record(releases / digest_value)
    target = channel / "baseline-pin.json"
    if exists(target):
        regular(target)
    with tempfile.TemporaryDirectory(prefix=".pin-", dir=channel) as tmp:
        stage = Path(tmp) / "pin.json"
        write_json(stage, {"schema_version": 1, "sha256": digest_value})
        os.replace(stage, target)
        fsync_dir(channel)


def choose(records, protected, keep, age, now):
    ordered = sorted(records, key=lambda p: (records[p][0], p.name), reverse=True)
    protected = set(protected) | set(ordered[:keep])
    return [p for p in ordered if p not in protected and
            now - records[p][0] >= age * 3600 * 10**9]


def plan_candidates(root, keep, age, now, current=None):
    records = {p: candidate_record(p) for p in root.iterdir() if RUN.fullmatch(p.name)}
    protected = set()
    if current is not None:
        if current not in records:
            raise ValueError("Current candidate bundle missing")
        protected.add(current)
    state_path = root / "candidate-cache.json"
    if exists(state_path):
        regular(state_path)
        state = read_json(state_path)
        name = state.get("run")
        if (state.get("schema_version") != 1 or not isinstance(name, str)
                or not RUN.fullmatch(name) or root / name not in records
                or state.get("files") != records[root / name][1]):
            raise ValueError("Invalid candidate cache; refusing cleanup")
        protected.add(root / name)
    return choose(records, protected, keep, age, now)


def plan_releases(root, keep, age, now):
    channel = root / "publication"
    if not exists(channel):
        return []
    private_dir(channel)
    releases = channel / "releases"
    if not exists(releases) and not exists(channel / "latest.json"):
        return []
    if not stat.S_ISDIR(releases.lstat().st_mode):
        raise ValueError("Unsafe private release store")
    records = {p: release_record(p) for p in releases.iterdir() if DIGEST.fullmatch(p.name)}
    regular(channel / "latest.json")
    active = validate_manifest(channel / "latest.json", "releases", "geoip.dat", "geoip")
    active_path = releases / active["sha256"]
    if active_path not in records or records[active_path][1] != active:
        raise ValueError("Active private release is inconsistent")
    if digest(channel / "geoip.dat") != active["sha256"]:
        raise ValueError("Active private flat DAT is inconsistent")
    pin = channel / "baseline-pin.json"
    if not exists(pin):
        raise ValueError("No baseline pin; select maxmind or explicitly pin a known baseline")
    regular(pin)
    value = read_json(pin)
    name = value.get("sha256")
    if (value.get("schema_version") != 1 or not isinstance(name, str)
            or not DIGEST.fullmatch(name) or releases / name not in records):
        raise ValueError("Invalid private baseline pin")
    protected = {active_path, releases / name}
    backup = channel / "geoip.dat.bak"
    if exists(backup):
        previous = releases / digest(backup)
        if previous in records:
            protected.add(previous)
    return choose(records, protected, keep, age, now)


def run(root, config, dry_run=True, *, candidates=True, releases=True, current=None, now_ns=None):
    """Caller holds updater lock throughout; also lock standalone candidate runs."""
    from private_publication import private_root
    root = private_root(root)
    c = options(config, "candidate_retention", 3)
    r = options(config, "private_release_retention", 5)
    now = time.time_ns() if now_ns is None else now_ns
    plans = []
    # Validate both enabled stores before deleting anything.
    if candidates and c[0]:
        plans.extend(plan_candidates(root, *c[1:], now, current))
    if releases and r[0]:
        plans.extend(plan_releases(root, *r[1:], now))
    with ExitStack() as stack:
        # A standalone build may hold a run-local lock rather than updater lock.
        for path in plans:
            if path.parent == root:
                fd = os.open(path / ".candidate.lock", os.O_RDONLY | os.O_NOFOLLOW)
                lock = stack.enter_context(os.fdopen(fd, "rb"))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                candidate_record(path)
            else:
                release_record(path)
        checked = []
        if candidates and c[0]:
            checked.extend(plan_candidates(root, *c[1:], now, current))
        if releases and r[0]:
            checked.extend(plan_releases(root, *r[1:], now))
        if checked != plans:
            raise ValueError("Private retention plan changed while acquiring locks")
        for path in plans:
            print(f"Private retention {'would remove' if dry_run else 'removed'}: {path}", flush=True)
            if not dry_run:
                shutil.rmtree(path)
                fsync_dir(path.parent)
    print(f"Private retention targets: {len(plans)}", flush=True)
    return plans


def maintain(root, config, **kwargs):
    # A maintenance error must not misrepresent an already committed release.
    try:
        if any(options(config, key, n)[0] for key, n in (
                ("candidate_retention", 3), ("private_release_retention", 5))):
            run(root, config, dry_run=False, **kwargs)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"Private retention skipped: {exc}", flush=True)


def main():
    from private_publication import private_root, LOCK
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--config", type=Path, default=Path("/opt/maxmind-updater/config.yaml"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true")
    action.add_argument("--pin-baseline", metavar="SHA256",
                        help="Explicitly identify an existing known MaxMind-only release")
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text())
        with LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            root = private_root(args.root)
            if args.pin_baseline:
                pin_baseline(root, args.pin_baseline)
                print("Private baseline pinned", flush=True)
            else:
                run(root, config, dry_run=not args.apply)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(f"Private retention rejected: {exc}") from exc


if __name__ == "__main__":
    main()
