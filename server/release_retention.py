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
INTENT = ".retention-delete.json"
PREP = ".retention-delete.preparing"
TRASH = ".retention-trash-"
HANDOFF = ".baseline-handoff.json"
HANDOFF_PREP = ".baseline-handoff.preparing"
HANDOFF_PIN = ".baseline-handoff-pin"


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


def handoff_pending(root):
    return any(present(path) for path in (root / HANDOFF, root / HANDOFF_PREP,
                root.parent / "baseline-store" / HANDOFF_PIN))


def assert_no_handoff(root):
    if handoff_pending(root):
        raise ValueError("Unresolved baseline handoff; recover before writing")


def protected_baseline(root):
    """Validate the independent pin and both immutable copies before pruning.

    Explicit internal opt-in only. Caller must hold the global updater lock
    and establish MaxMind provenance when creating the pin.
    """
    assert_no_handoff(root)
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


def plan_store(root, spec, old, keep, grace, now, protected_geoip=frozenset(),
               protected_module=frozenset()):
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
    extra_protected = protected_geoip if store == "releases" else protected_module
    if not extra_protected <= entries.keys():
        raise ValueError("Protected baseline missing from releases" if store == "releases"
                         else "Protected release missing from " + store)
    protected.update(extra_protected)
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


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def owned_file(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
        raise ValueError(f"Unsafe retention file: {path}")
    return st


def owned_dir(path, private=False):
    st = path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or
            (private and st.st_mode & 0o077)):
        raise ValueError(f"Unsafe retention directory: {path}")
    return st


def trash_paths(root):
    result = []
    for store, *_ in STORES:
        parent = root / store
        if present(parent):
            if not directory(parent):
                raise ValueError(f"Unsafe retention store: {parent}")
            result.extend(p for p in parent.iterdir() if p.name.startswith(TRASH))
    return result


def assert_no_deletion(root):
    if present(root / INTENT) or present(root / PREP) or trash_paths(root):
        raise ValueError("Unresolved retention deletion; recover before writing")


def private_transaction_root(root):
    if (root.resolve() != root or root.name != "geobase" or
            any(root == p or root.is_relative_to(p) for p in
                (Path("/opt"), Path("/var/www"), Path("/usr/share/nginx")))):
        raise ValueError("Transactional retention requires isolated geobase")
    owned_dir(root, private=True)
    owned_dir(root.parent, private=True)
    for store, *_ in STORES:
        if present(root / store):
            owned_dir(root / store)


def release_files(spec):
    _, _, filename, _, extra = spec
    return {filename, filename + ".sha256", "manifest.json"} | extra


def read_intent(root):
    path = root / INTENT
    owned_file(path)
    record = read_json(path)
    if (set(record) != {"schema_version", "store", "digest", "stamp", "files"} or
            type(record["schema_version"]) is not int or record["schema_version"] != 1 or
            not isinstance(record["digest"], str) or not DIGEST.fullmatch(record["digest"])):
        raise ValueError("Invalid retention intent")
    spec = next((item for item in STORES if item[0] == record["store"]), None)
    if spec is None:
        raise ValueError("Invalid retention intent store")
    stamp, hashes = record["stamp"], record["files"]
    if (not isinstance(stamp, dict) or set(stamp) != {"mtime_ns", "inode", "device"} or
            any(type(v) is not int or v < 0 for v in stamp.values()) or
            not isinstance(hashes, dict) or set(hashes) != release_files(spec) or
            any(not isinstance(v, str) or not DIGEST.fullmatch(v) for v in hashes.values()) or
            hashes[spec[2]] != record["digest"]):
        raise ValueError("Invalid retention intent content")
    return record, spec


def check_not_protected(root, record, spec, protected):
    store, latest, filename, key, _ = spec
    digest = record["digest"]
    active = validate_manifest(root / latest, store, filename, key)["sha256"]
    from release_leases import protected_sets
    leased = protected_sets(root)
    if digest == active or digest in leased[store] or (store == "releases" and digest in protected):
        raise ValueError("Retention intent refers to protected release")


def checked_members(path, record, *, partial):
    st = owned_dir(path)
    stamp = record["stamp"]
    if st.st_ino != stamp["inode"] or st.st_dev != stamp["device"]:
        raise ValueError("Retention directory identity mismatch")
    if not partial and fingerprint(st) != stamp:
        raise ValueError("Retention release changed")
    entries = sorted(path.iterdir())
    names = {p.name for p in entries}
    if not names <= record["files"].keys() or (not partial and names != record["files"].keys()):
        raise ValueError("Unexpected retention release contents")
    for p in entries:
        owned_file(p)
        if sha256(p) != record["files"][p.name]:
            raise ValueError(f"Retention file hash mismatch: {p}")
    return entries


def write_intent(root, record, checkpoint):
    # Fixed preparation file makes a killed intent write recognizable.
    path = root / PREP
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(_json_bytes(record))
        handle.flush()
        os.fsync(handle.fileno())
    sync_dir(root)
    checkpoint("intent-preparing")
    os.rename(path, root / INTENT)
    sync_dir(root)
    checkpoint("intent-committed")


def finish_delete(root, trash, record, checkpoint):
    entries = checked_members(trash, record, partial=True)
    for index, path in enumerate(entries):
        path.unlink()
        sync_dir(trash)
        if index == 0:
            checkpoint("delete-partial")
    trash.rmdir()
    sync_dir(trash.parent)
    checkpoint("trash-removed")
    (root / INTENT).unlink()
    sync_dir(root)


def recover_deletion(root, protected, checkpoint):
    """Reconcile one deletion; caller already validated both active stores.

    Pre-rename intent is cancelled and policy is evaluated again. Rename is
    the removal commit; only its authenticated remaining scratch is erased.
    """
    from publication_authority import require
    require(root)
    trash = trash_paths(root)
    if present(root / PREP):
        if present(root / INTENT) or trash:
            raise ValueError("Conflicting retention deletion phases")
        owned_file(root / PREP)
        (root / PREP).unlink()
        sync_dir(root)
        return 0
    if not present(root / INTENT):
        if trash:
            raise ValueError("Retention quarantine without intent")
        return 0
    record, spec = read_intent(root)
    check_not_protected(root, record, spec, protected)
    source = root / record["store"] / record["digest"]
    dest = source.with_name(TRASH + source.name)
    if any(path != dest for path in trash):
        raise ValueError("Conflicting retention quarantine")
    if present(source):
        if trash:
            raise ValueError("Retention source and quarantine both exist")
        checked_members(source, record, partial=False)
        (root / INTENT).unlink()
        sync_dir(root)
        return 0
    if present(dest):
        finish_delete(root, dest, record, checkpoint)
    else:
        # Directory removal was already committed; only the intent remains.
        (root / INTENT).unlink()
        sync_dir(root)
    return 1


def deletion_pending(root):
    return bool(present(root / INTENT) or present(root / PREP) or trash_paths(root))


def recover_pending(config, *, checkpoint=lambda _: None):
    """Finish/cancel an existing isolated deletion, never start a new one.

    Recovery is independent of retention.enabled and the grace clock.
    Caller holds the global lock. Validate both stores and the pin first.
    No policy state is written; a later scheduled pass reconciles it.
    """
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    root = output.parent
    from publication_authority import require
    require(root)
    private_transaction_root(root)
    protected = {protected_baseline(root)}
    if not deletion_pending(root):
        return 0
    from release_leases import protected_sets
    leased = protected_sets(root)
    protected.update(leased["releases"])
    _, keep, hours = options(config)
    old = read_state(root / STATE_NAME)
    for spec in STORES:
        plan_store(root, spec, old, keep, hours * 3600 * 10**9,
                   time.time_ns(), protected, leased["module-releases"])
    recovered = recover_deletion(root, protected, checkpoint)
    assert_no_deletion(root)
    return recovered


def delete_transaction(root, entry, stamp, protected, checkpoint):
    from publication_authority import require
    require(root)
    assert_no_deletion(root)
    spec = next(item for item in STORES if item[0] == entry.parent.name)
    record = {"schema_version": 1, "store": spec[0], "digest": entry.name,
              "stamp": stamp, "files": {}}
    for name in release_files(spec):
        path = entry / name
        owned_file(path)
        record["files"][name] = sha256(path)
    if record["files"][spec[2]] != entry.name:
        raise ValueError("Retention payload hash mismatch")
    check_not_protected(root, record, spec, protected)
    checked_members(entry, record, partial=False)
    write_intent(root, record, checkpoint)
    trash = entry.with_name(TRASH + entry.name)
    os.rename(entry, trash)
    sync_dir(entry.parent)
    checkpoint("quarantined")
    finish_delete(root, trash, record, checkpoint)


def run(config, dry_run=False, now_ns=None, *, protect_baseline=False,
        transactional=False, checkpoint=lambda _: None):
    if type(protect_baseline) is not bool or type(transactional) is not bool:
        raise ValueError("Retention mode flags must be boolean")
    if transactional and not protect_baseline:
        raise ValueError("Transactional retention requires protected baseline")
    enabled, keep, hours = options(config)
    if not enabled:
        print("Release retention disabled")
        return 0
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    root = output.parent
    from publication_authority import require, marker, assert_module_clear
    if not dry_run:
        require(root)
    if marker(root) is not None:
        assert_module_clear(root)
        if not (transactional and protect_baseline):
            raise ValueError("Coordinated retention requires transactional protected mode")
    if not directory(root):
        raise ValueError(f"Unsafe publication directory: {root}")
    if transactional:
        private_transaction_root(root)
    else:
        assert_no_deletion(root)
    assert_no_handoff(root)
    if any(present(root.parent / "coordination" / name) for name in
           (".prepared-import.json", ".prepared-import.preparing")):
        raise ValueError("Unresolved prepared import; retention blocked")
    protected = {protected_baseline(root)} if protect_baseline else set()
    from release_leases import protected_sets
    leased = protected_sets(root)
    protected.update(leased["releases"])
    state_path = root / STATE_NAME
    old = read_state(state_path)
    now = time.time_ns() if now_ns is None else now_ns
    grace = hours * 3600 * 10**9
    records, deletions = {}, []
    # Validate both stores before removing anything.
    for spec in STORES:
        found, planned = plan_store(root, spec, old, keep, grace, now, protected,
                                    leased["module-releases"])
        records.update(found)
        deletions.extend(planned)
    for entry, stamp in deletions:
        st = entry.lstat()
        if not stat.S_ISDIR(st.st_mode) or fingerprint(st) != stamp:
            raise ValueError(f"Release changed during retention planning: {entry}")
    if dry_run:
        assert_no_deletion(root)
        print(f"Retention dry-run: would delete {len(deletions)} release(s); no state written")
        return len(deletions)
    recovered = recover_deletion(root, protected, checkpoint) if transactional else 0
    for entry, stamp in deletions:
        if transactional:
            delete_transaction(root, entry, stamp, protected, checkpoint)
        else:
            shutil.rmtree(entry)
        print(f"Retention removed: {entry.parent.name}/{entry.name}")
    _atomic_write(state_path, _json_bytes({"schema_version": 1, "candidates": records}))
    if transactional:
        sync_dir(root)
    total = recovered + len(deletions)
    print(f"Retention completed: removed {total} release(s)")
    return total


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
