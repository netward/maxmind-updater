#!/usr/bin/env python3
"""Rehearse independent baseline retention on a fresh isolated copy only."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import tempfile
import time
import sys

import rehearse_public_rollback as rb
import rehearse_public_crash as journal
import release_retention as retention
from geobase_release import _atomic_write, _json_bytes

PIN = "baseline-pin.json"


def store_root(config, store):
    public = journal.root_for(config)
    if store != public.parent / "baseline-store" or store.resolve() != store:
        raise ValueError("Expected independent sibling baseline store")
    journal.private_dir(store)
    journal.private_dir(store / "releases")
    return public


def inspect(config, store):
    store_root(config, store)
    pin_path = store / PIN
    journal.file_hash(pin_path)
    pin = retention.read_json(pin_path)
    if (set(pin) != {"schema_version", "sha256", "files"} or
            type(pin["schema_version"]) is not int or pin["schema_version"] != 1 or
            not isinstance(pin["sha256"], str) or not rb.DIGEST.fullmatch(pin["sha256"]) or
            not isinstance(pin["files"], dict) or set(pin["files"]) != rb.GEO_FILES):
        raise ValueError("Invalid baseline pin")
    path = store / "releases" / pin["sha256"]
    if not rb.directory(path) or {p.name for p in path.iterdir()} != rb.GEO_FILES:
        raise ValueError("Invalid baseline release contents")
    for name in rb.GEO_FILES:
        expected = pin["files"][name]
        if not isinstance(expected, str) or not rb.DIGEST.fullmatch(expected) or journal.file_hash(path / name) != expected:
            raise ValueError("Baseline file hash mismatch: " + name)
    rb.release(store, pin["sha256"], config)
    return pin


def pin_active(config, store):
    public = store_root(config, store)
    from publication_authority import require
    require(public)
    retention.assert_no_handoff(public)
    retention.assert_no_deletion(public)
    journal.reject_orphans(public)
    if rb.present(public / journal.PENDING):
        raise ValueError("Pending publication transaction")
    # Caller must establish MaxMind-only provenance. A valid DAT alone
    # cannot prove origin; this rehearsal uses the known public baseline.
    digest = rb.output_snapshot(config, "geoip")["geoip.dat"]
    source, _ = rb.release(public, digest, config)
    hashes = {name: journal.file_hash(source / name) for name in rb.GEO_FILES}
    if rb.present(store / PIN):
        old = inspect(config, store)
        if old["sha256"] == digest:
            if old["files"] != hashes:
                raise ValueError("Existing baseline metadata differs")
            return old
    dest = store / "releases" / digest
    if not rb.present(dest):
        rb.require_space(config, "before baseline copy", [(store, sum((source / n).stat().st_size for n in rb.GEO_FILES) + rb.MIB)])
        stage = Path(tempfile.mkdtemp(prefix=".baseline-", dir=store))
        rb.copy_release(source, stage / digest, rb.GEO_FILES)
        local = stage / digest
        if {n: journal.file_hash(local / n) for n in rb.GEO_FILES} != hashes:
            raise ValueError("Baseline copy differs from source")
        rb.fsync_dir(local)
        rb.fsync_dir(stage)
        os.rename(local, dest)
        rb.fsync_dir(store / "releases")
        rb.fsync_dir(stage)
        stage.rmdir()
        rb.fsync_dir(store)
    if not rb.directory(dest) or {p.name for p in dest.iterdir()} != rb.GEO_FILES or {n: journal.file_hash(dest / n) for n in rb.GEO_FILES} != hashes:
        raise ValueError("Existing immutable baseline differs")
    rb.release(store, digest, config)
    pin = {"schema_version": 1, "sha256": digest, "files": hashes}
    _atomic_write(store / PIN, _json_bytes(pin))
    rb.fsync_dir(store)
    return inspect(config, store)


def restore_release(config, store):
    public = store_root(config, store)
    from publication_authority import require
    require(public)
    retention.assert_no_handoff(public)
    retention.assert_no_deletion(public)
    journal.reject_orphans(public)
    if rb.present(public / journal.PENDING):
        raise ValueError("Pending publication transaction")
    pin = inspect(config, store)
    digest = pin["sha256"]
    src = store / "releases" / digest
    dest = public / "releases" / digest
    if not rb.directory(dest.parent):
        raise ValueError("Unsafe release directory")
    if not rb.present(dest):
        rb.require_space(config, "before baseline import", [(public, sum((src / n).stat().st_size for n in rb.GEO_FILES) + rb.MIB)])
        stage = Path(tempfile.mkdtemp(prefix=".baseline-import-", dir=dest.parent))
        rb.copy_release(src, stage / digest, rb.GEO_FILES)
        local = stage / digest
        if {n: journal.file_hash(local / n) for n in rb.GEO_FILES} != pin["files"]:
            raise ValueError("Baseline import differs")
        rb.fsync_dir(local)
        rb.fsync_dir(stage)
        os.rename(local, dest)
        rb.fsync_dir(dest.parent)
        rb.fsync_dir(stage)
        stage.rmdir()
        rb.fsync_dir(dest.parent)
    if not rb.directory(dest) or {p.name for p in dest.iterdir()} != rb.GEO_FILES or {n: journal.file_hash(dest / n) for n in rb.GEO_FILES} != pin["files"]:
        raise ValueError("Public release differs from pinned baseline")
    rb.release(public, digest, config)
    return digest


def rehearsal(config, parent, target):
    evidence = {}
    def exercise(local, digest):
        root = journal.root_for(local)
        store = root.parent / "baseline-store"
        if not evidence:
            store.mkdir(mode=0o700)
            (store / "releases").mkdir(mode=0o700)
            pin = pin_active(local, store)
            original = pin["sha256"]
            result = journal.switch(local, digest)
            # Advance only retention's supplied test clock, not the host
            # clock; use a different retention policy only in this copy.
            retained = deepcopy(local)
            retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
            os.utime(root / "releases" / digest, None)
            now = max(time.time_ns(), (root / "releases" / original).stat().st_mtime_ns,
                      (root / "releases" / digest).stat().st_mtime_ns)
            # Explicitly order isolated release directories for keep_last.
            os.utime(root / "releases" / digest, ns=(now+1, now+1))
            now += 1
            if retention.run(retained, now_ns=now) != 0:
                raise ValueError("Unexpected first retention deletion")
            later = now + 49 * 3600 * 10**9
            if retention.run(retained, now_ns=later) != 1 or rb.present(root / "releases" / original):
                raise ValueError("Expected isolated baseline release to be pruned")
            if inspect(local, store) != pin:
                raise ValueError("Independent baseline changed")
            evidence.update(baseline_sha256=original, baseline_files=pin["files"],
                            isolated_release_removed=True, baseline_survived=True,
                            simulated_retention_hours=49)
            return result
        start = time.monotonic()
        if restore_release(local, store) != digest:
            raise ValueError("Unexpected pinned release")
        result = journal.switch(local, digest)
        evidence["import_and_switch_seconds"] = round(time.monotonic() - start, 3)
        if inspect(local, store)["files"] != evidence["baseline_files"]:
            raise ValueError("Baseline changed after restore")
        evidence["baseline_restored"] = True
        return result
    result = rb.rehearse(config, parent, target, switch=exercise)
    result["scope"] = "isolated-baseline-retention"
    result["baseline"] = evidence
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="distinct known public MaxMind release SHA256")
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, Path("/root"), args.target)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Baseline rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
