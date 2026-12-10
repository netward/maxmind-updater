#!/usr/bin/env python3
"""Offline three-release pin rotation; only known MaxMind fixture inputs."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import sys
import shutil
import tempfile
import time

import rehearse_publication_mode as mode
from build_cache import run_independent_geoip
from geobase_release import _atomic_write, _json_bytes, validate_build

rb, baseline, journal = mode.rb, mode.baseline, mode.journal


def clear_scratch(dest):
    from publication_authority import guard_store_path
    guard_store_path(dest)
    if not rb.directory(dest.parent):
        raise ValueError("Unsafe release parent")
    # A deterministic scratch name makes a killed copy retryable. Only
    # this target's private scratch is discarded; never an immutable release.
    scratch = dest.parent / (".rotation-" + dest.name)
    if rb.present(scratch):
        journal.private_dir(scratch)
        for entry in scratch.rglob("*"):
            if entry.is_symlink() or entry.stat().st_uid != os.geteuid() or not (rb.directory(entry) or rb.regular(entry)):
                raise ValueError("Unsafe rotation scratch")
            if entry.is_file() and entry.stat().st_nlink != 1:
                raise ValueError("Unsafe rotation scratch hardlink")
        shutil.rmtree(scratch)
        rb.fsync_dir(dest.parent)
    return scratch


def copy_verified(config, src, dest, *, checkpoint=lambda _: None, label="release"):
    """Import a complete immutable release, never replace an existing one."""
    expected = mode.hashes(src)
    scratch = clear_scratch(dest)
    if not rb.present(dest):
        rb.require_space(config, "before rotation release copy",
                         [(dest.parent, sum((src / n).stat().st_size for n in rb.GEO_FILES) + rb.MIB)])
        scratch.mkdir(mode=0o700)
        rb.fsync_dir(dest.parent)
        checkpoint(label + "-scratch")
        stage = scratch / dest.name
        rb.copy_release(src, stage, rb.GEO_FILES)
        if mode.hashes(stage) != expected:
            raise ValueError("Rotation copy differs")
        rb.fsync_dir(stage)
        rb.fsync_dir(scratch)
        checkpoint(label + "-staged")
        os.rename(stage, dest)
        rb.fsync_dir(dest.parent)
        scratch.rmdir()
        rb.fsync_dir(dest.parent)
    if mode.hashes(dest) != expected:
        raise ValueError("Immutable rotation destination differs")
    rb.fsync_dir(dest)
    rb.fsync_dir(dest.parent)


def rotate(config, store, fixture, source_config, workspace, digest, *, checkpoint=lambda _: None):
    """Commit a new pin only while a distinct surrogate is active.

    Caller holds the global lock and has just run the independent builder
    in the private sibling workspace. This is not a production entrypoint.
    """
    root = baseline.store_root(config, store)
    from publication_authority import require
    require(root)
    source_root = rb.root_for(source_config).resolve()
    if (root == source_root or root.is_relative_to(source_root)
            or source_root.is_relative_to(root)
            or root.is_relative_to(Path("/opt/maxmind-updater"))
            or root.is_relative_to(Path("/var/www"))
            or root.is_relative_to(Path("/usr/share/nginx"))):
        raise ValueError("Expected separate isolated publication")
    if workspace != root.parent / "independent-cache" or workspace.resolve() != workspace:
        raise ValueError("Expected sibling independent cache workspace")
    journal.private_dir(workspace)
    old = baseline.inspect(config, store)
    decision = mode.plan(config, store, fixture, "auto", eligible=True)
    if decision["changed"] or decision["from"] != fixture["sha256"]:
        raise ValueError("Rotation requires active surrogate")
    if digest == fixture["sha256"]:
        raise ValueError("New baseline collides with surrogate")
    local = deepcopy(source_config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    if rb.output_snapshot(local, "geoip")["geoip.dat"] != digest:
        raise ValueError("Independent active digest mismatch")
    src, manifest = rb.release(workspace / "geobase", digest, local)
    # Compare against previous MaxMind, never the active surrogate.
    _, previous = rb.release(store, old["sha256"], config)
    validate_build(src / "geoip.dat", config, src / "report.json", previous)
    hot = root / "releases" / digest
    if rb.present(hot):
        clear_scratch(hot)
        # Same DAT may have a different publication timestamp. Reuse an
        # existing immutable release only if its semantic fields and report agree.
        canonical, existing = rb.release(root, digest, config)
        if any(existing[k] != manifest[k] for k in ("sha256", "size_bytes", "groups", "tags")):
            raise ValueError("Existing hot release metadata differs")
        if journal.file_hash(canonical / "report.json") != journal.file_hash(src / "report.json"):
            raise ValueError("Existing hot release report differs")
    else:
        copy_verified(config, src, hot, checkpoint=checkpoint, label="hot")
        canonical, _ = rb.release(root, digest, config)
    checkpoint("hot-ready")
    cold = store / "releases" / digest
    copy_verified(config, canonical, cold, checkpoint=checkpoint, label="cold")
    checkpoint("cold-ready")
    rb.release(store, digest, config)
    new = {"schema_version": 1, "sha256": digest, "files": mode.hashes(canonical)}
    if mode.hashes(cold) != new["files"]:
        raise ValueError("New hot/cold copies differ")
    if baseline.inspect(config, store) != old:
        raise ValueError("Pin changed during preparation")
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    if public["geoip"]["geoip.dat"] != fixture["sha256"]:
        raise ValueError("Surrogate changed during preparation")
    checkpoint("before-pin")
    if new != old:
        _atomic_write(store / baseline.PIN, _json_bytes(new))
        rb.fsync_dir(store)
    checkpoint("after-pin")
    if baseline.inspect(config, store) != new:
        raise ValueError("New pin postcondition failed")
    if any(rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Active publication changed during pin rotation")
    if mode.hashes(store / "releases" / old["sha256"]) != old["files"] or mode.hashes(root / "releases" / old["sha256"]) != old["files"]:
        raise ValueError("Previous baseline was lost")
    return {"old": old["sha256"], "new": digest, "changed": new != old,
            "old_preserved": True, "hot_cold_equal": True,
            "surrogate_unchanged": True, "promotion_authorized": False}


def rehearsal(config, source, parent, target, previous_store, previous_digest):
    # Explicit historical pin from a prior isolated acceptance, not live pinning.
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(previous_store.parent / "geobase/geoip.dat")
    prior = baseline.inspect(historical, previous_store)
    if prior["sha256"] != previous_digest:
        raise ValueError("Historical baseline pin does not match expected digest")
    live = rb.output_snapshot(config, "geoip")["geoip.dat"]
    if len({live, target, previous_digest}) != 3:
        raise ValueError("Three distinct known MaxMind releases required")
    evidence = {}

    def exercise(local, digest):
        root = journal.root_for(local)
        store = root.parent / "baseline-store"
        workspace = root.parent / "independent-cache"
        if not evidence:
            old_hot = root / "releases" / previous_digest
            copy_verified(local, previous_store / "releases" / previous_digest, old_hot)
            journal.switch(local, previous_digest)
            store.mkdir(mode=0o700)
            (store / "releases").mkdir(mode=0o700)
            pin = baseline.pin_active(local, store)
            if pin != prior:
                raise ValueError("Historical pin import differs")
            fixture = {"sha256": digest, "files": mode.hashes(root / "releases" / digest)}
            activation = mode.apply(local, store, fixture, "candidate", eligible=True)
            workspace.mkdir(mode=0o700)
            start = time.monotonic()
            built = run_independent_geoip(source, config, workspace)
            build_seconds = round(time.monotonic() - start, 3)
            if not built["rebuilt"] or built["sha256"] != live:
                raise ValueError("Expected new build to reproduce current known MaxMind")
            start = time.monotonic()
            rotated = rotate(local, store, fixture, config, workspace, built["sha256"])
            rotated["seconds"] = round(time.monotonic() - start, 3)
            if not rotated["changed"]:
                raise ValueError("Expected actual pin rotation")
            retained = mode.apply(local, store, fixture, "auto", eligible=True)
            if retained["changed"]:
                raise ValueError("Eligible surrogate not retained")
            evidence.update(fixture=fixture, activation=activation,
                            build={**built, "seconds": build_seconds},
                            rotation=rotated, retained=retained)
            return {"from": live, "to": digest, "changed": True}
        fallback = mode.apply(local, store, evidence["fixture"], "auto")
        if fallback["to"] != digest or not fallback["changed"]:
            raise ValueError("Fallback did not select rotated baseline")
        evidence["fallback"] = fallback
        return dict(fallback)

    report = rb.rehearse(config, parent, target, switch=exercise)
    if baseline.inspect(historical, previous_store) != prior:
        raise ValueError("Historical source pin changed")
    report["scope"] = "isolated-three-release-pin-rotation"
    report["rotation"] = evidence
    return report


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="known historical MaxMind surrogate")
    parser.add_argument("--previous-store", type=Path, required=True)
    parser.add_argument("--previous", required=True, help="expected historical baseline SHA256")
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, source, Path("/root"), args.target,
                                   args.previous_store, args.previous)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Rotation rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
