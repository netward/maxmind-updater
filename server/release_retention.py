#!/usr/bin/env python3
"""Conservative, opt-in retention of immutable published releases."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

from geobase_release import _atomic_write, _json_bytes, sha256

LOCK = Path("/run/lock/maxmind-updater.lock")
DEFAULT_CONFIG = Path("/opt/maxmind-updater/config.yaml")
DIGEST = re.compile(r"[0-9a-f]{64}")
STORES = (
    ("releases", "latest.json", "geoip.dat", "geoip", {"report.json"}),
    ("module-releases", "module-latest.json", "module.txt", "module", set()),
)
STATE_NAME = ".retention-state.json"


def regular(path):
    return stat.S_ISREG(path.lstat().st_mode)


def directory(path):
    return stat.S_ISDIR(path.lstat().st_mode)


def present(path):
    return path.exists() or path.is_symlink()


def read_json(path):
    if not regular(path) or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError(f"Unsafe JSON file: {path}")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    return value


def validate_manifest(path, store, filename, key, expected=None):
    value = read_json(path)
    digest = value.get("sha256")
    if (type(value.get("schema_version")) is not int or
            value["schema_version"] != 1 or not isinstance(digest, str) or
            not DIGEST.fullmatch(digest) or value.get("version") != digest or
            (expected is not None and digest != expected) or
            type(value.get("size_bytes")) is not int or value["size_bytes"] <= 0 or
            value.get("files") != {
                key: f"{store}/{digest}/{filename}",
                "sha256": f"{store}/{digest}/{filename}.sha256"}):
        raise ValueError(f"Invalid release manifest: {path}")
    return value


def options(config):
    if not isinstance(config, dict):
        raise ValueError("Invalid configuration")
    cfg = config.get("retention", {})
    if not isinstance(cfg, dict) or type(cfg.get("enabled", False)) is not bool:
        raise ValueError("retention.enabled must be a YAML boolean")
    keep = cfg.get("keep_last", 7)
    hours = cfg.get("min_age_hours", 48)
    if type(keep) is not int or keep < 1:
        raise ValueError("retention.keep_last must be a positive integer")
    if type(hours) is not int or hours < 48:
        raise ValueError("retention.min_age_hours must be an integer >= 48")
    return cfg.get("enabled", False), keep, hours


def read_state(path):
    if not present(path):
        return {}
    state = read_json(path)
    if (set(state) != {"schema_version", "candidates"} or
            type(state["schema_version"]) is not int or state["schema_version"] != 1):
        raise ValueError("Invalid retention state")
    records = state["candidates"]
    if not isinstance(records, dict):
        raise ValueError("Invalid retention candidate state")
    for key, value in records.items():
        parts = key.split("/")
        if (len(parts) != 2 or parts[0] not in {s[0] for s in STORES} or
                not DIGEST.fullmatch(parts[1]) or not isinstance(value, dict) or
                set(value) != {"first_seen_ns", "mtime_ns", "inode", "device"} or
                any(type(v) is not int or v < 0 for v in value.values())):
            raise ValueError(f"Invalid retention record: {key}")
    return records


def fingerprint(st):
    return {"mtime_ns": st.st_mtime_ns, "inode": st.st_ino, "device": st.st_dev}


def protected_baseline(root):
    """Validate the independent pin and both immutable copies before pruning.

    Explicit internal opt-in only. Caller must hold the global updater lock
    and establish MaxMind provenance when creating the pin.
    """
    for name in (".publication-preparing", ".publication-txn", ".publication-done"):
        if present(root / name):
            raise ValueError("Unresolved publication journal: " + name)
    store = root.parent / "baseline-store"
    for path in (store, store / "releases"):
        if (not directory(path) or path.resolve() != path or
                path.stat().st_mode & 0o077 or path.stat().st_uid != os.geteuid()):
            raise ValueError(f"Unsafe baseline store: {path}")
    pin = read_json(store / "baseline-pin.json")
    required = {"geoip.dat", "geoip.dat.sha256", "manifest.json", "report.json"}
    digest = pin.get("sha256")
    hashes = pin.get("files")
    if (set(pin) != {"schema_version", "sha256", "files"} or
            type(pin["schema_version"]) is not int or pin["schema_version"] != 1 or
            not isinstance(digest, str) or not DIGEST.fullmatch(digest) or
            not isinstance(hashes, dict) or set(hashes) != required or
            any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in hashes.values()) or
            hashes["geoip.dat"] != digest):
        raise ValueError("Invalid baseline pin")
    for parent in (store / "releases", root / "releases"):
        if not directory(parent):
            raise ValueError(f"Unsafe baseline release parent: {parent}")
        release = parent / digest
        if not present(release) or not directory(release) or {p.name for p in release.iterdir()} != required:
            raise ValueError(f"Missing or incomplete baseline release: {release}")
        for name, expected in hashes.items():
            path = release / name
            if not regular(path) or sha256(path) != expected:
                raise ValueError(f"Baseline integrity mismatch: {path}")
    return digest


def plan_store(root, spec, old, keep, grace, now, protected_geoip=frozenset()):
    store, latest, filename, key, extra = spec
    releases, current = root / store, root / latest
    if not present(releases) and not present(current):
        return {}, []
    if not directory(releases):
        raise ValueError(f"Unsafe releases directory: {releases}")
    active = validate_manifest(current, store, filename, key)
    entries = {}
    for entry in releases.iterdir():
        if not DIGEST.fullmatch(entry.name):
            continue
        if not directory(entry):
            raise ValueError(f"Unsafe release directory: {entry}")
        required = {filename, filename + ".sha256", "manifest.json"} | extra
        if {p.name for p in entry.iterdir()} != required:
            raise ValueError(f"Unexpected release contents: {entry}")
        if not all(regular(entry / name) for name in required):
            raise ValueError(f"Unsafe release contents: {entry}")
        manifest = validate_manifest(entry / "manifest.json", store, filename, key, entry.name)
        checksum = entry / (filename + ".sha256")
        if ((entry / filename).stat().st_size != manifest["size_bytes"] or
                checksum.stat().st_size != 65 or
                checksum.read_bytes() != (entry.name + "\n").encode("ascii")):
            raise ValueError(f"Incomplete release: {entry}")
        entries[entry.name] = (entry, entry.stat(), manifest)
    if active["sha256"] not in entries or active != entries[active["sha256"]][2]:
        raise ValueError(f"Current release missing or inconsistent: {current}")

    newest = sorted(entries, key=lambda digest: (entries[digest][1].st_mtime_ns, digest), reverse=True)
    protected = set(newest[:keep]) | {active["sha256"]}
    if store == "releases":
        if not protected_geoip <= entries.keys():
            raise ValueError("Protected baseline missing from releases")
        protected.update(protected_geoip)
    print(f"Retention {store}: {len(entries)} release(s), {len(protected)} protected")
    records, deletions = {}, []
    for digest, (entry, st, _) in entries.items():
        if digest in protected:
            continue
        name = f"{store}/{digest}"
        stamp = fingerprint(st)
        previous = old.get(name, {})
        first = previous.get("first_seen_ns", now)
        if first > now or any(previous.get(k) != v for k, v in stamp.items()):
            first = now
        if now - max(first, st.st_mtime_ns) >= grace:
            deletions.append((entry, stamp))
            print(f"Retention eligible: {name}")
        else:
            records[name] = {"first_seen_ns": first, **stamp}
            print(f"Retention grace: {name}")
    return records, deletions


def run(config, dry_run=False, now_ns=None, *, protect_baseline=False):
    if type(protect_baseline) is not bool:
        raise ValueError("protect_baseline must be a boolean")
    enabled, keep, hours = options(config)
    if not enabled:
        print("Release retention disabled")
        return 0
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    root = output.parent
    if not directory(root):
        raise ValueError(f"Unsafe publication directory: {root}")
    protected = {protected_baseline(root)} if protect_baseline else set()
    state_path = root / STATE_NAME
    old = read_state(state_path)
    now = time.time_ns() if now_ns is None else now_ns
    grace = hours * 3600 * 10**9
    records, deletions = {}, []
    # Validate both stores before removing anything.
    for spec in STORES:
        found, planned = plan_store(root, spec, old, keep, grace, now, protected)
        records.update(found)
        deletions.extend(planned)
    for entry, stamp in deletions:
        st = entry.lstat()
        if not stat.S_ISDIR(st.st_mode) or fingerprint(st) != stamp:
            raise ValueError(f"Release changed during retention planning: {entry}")
    if dry_run:
        print(f"Retention dry-run: would delete {len(deletions)} release(s); no state written")
        return len(deletions)
    for entry, _ in deletions:
        shutil.rmtree(entry)
        print(f"Retention removed: {entry.parent.name}/{entry.name}")
    _atomic_write(state_path, _json_bytes({"schema_version": 1, "candidates": records}))
    print(f"Retention completed: removed {len(deletions)} release(s)")
    return len(deletions)


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--lock-held", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    def execute():
        run(yaml.safe_load(args.config.read_text(encoding="utf-8")), args.dry_run)

    try:
        if args.lock_held:
            st, expected = os.fstat(9), LOCK.stat()
            if (st.st_dev, st.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError("Inherited descriptor is not the server lock")
            fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
            execute()
        else:
            with LOCK.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                execute()
    except BlockingIOError:
        raise SystemExit(75)
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"Retention rejected: {exc}") from exc


if __name__ == "__main__":
    main()
