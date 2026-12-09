#!/usr/bin/env python3
"""Crash/retry rotation with actual SIGKILL in disposable copies of PR43 evidence."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time
import traceback

import rehearse_pin_rotation as rotation
from release_retention import run as retain, protected_baseline, read_json

rb, mode, baseline, journal = rotation.rb, rotation.mode, rotation.baseline, rotation.journal
POINTS = ("hot-scratch", "hot-staged", "cold-staged", "before-pin", "after-pin")


def kill_at(config, store, fixture, source_config, workspace, digest, point):
    if point not in POINTS:
        raise ValueError("Unknown checkpoint")
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            rotation.rotate(config, store, fixture, source_config, workspace, digest,
                            checkpoint=checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Rotation child did not reach requested checkpoint")


def exercise(config, store, fixture, source_config, workspace, digest, point):
    root = journal.root_for(config)
    old = baseline.inspect(config, store)
    if digest == old["sha256"]:
        raise ValueError("Need distinct new baseline")
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    kill_at(config, store, fixture, source_config, workspace, digest, point)
    start = time.monotonic()
    expected = digest if point == "after-pin" else old["sha256"]
    if protected_baseline(root) != expected or baseline.inspect(config, store)["sha256"] != expected:
        raise ValueError("Pin is not recoverable after kill")
    if any(rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Kill changed active publication")
    # Retention is safe before retry: current surrogate and committed pin
    # must both remain; incomplete scratch names are not immutable releases.
    retained = deepcopy(config)
    retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    now = max(time.time_ns(), *(p.stat().st_mtime_ns for p in (root / "releases").iterdir())) + 1
    retain(retained, now_ns=now, protect_baseline=True)
    if protected_baseline(root) != expected:
        raise ValueError("Retention changed pin")
    result = rotation.rotate(config, store, fixture, source_config, workspace, digest)
    if result["changed"] != (point != "after-pin"):
        raise ValueError("Unexpected retry outcome")
    if any(rb.present(parent / (".rotation-" + digest))
           for parent in (root / "releases", store / "releases")):
        raise ValueError("Rotation scratch remains after retry")
    if baseline.inspect(config, store)["sha256"] != digest or protected_baseline(root) != digest:
        raise ValueError("Retry did not commit new pin")
    if mode.hashes(store / "releases" / old["sha256"]) != old["files"]:
        raise ValueError("Old independent baseline lost")
    if any(rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Retry changed active publication")
    # Exercise physical removal of obsolete hot baseline while B is active.
    # Make B newest so C is protected specifically by the pin.
    now = max(time.time_ns(), *(p.stat().st_mtime_ns for p in (root / "releases").iterdir())) + 1
    os.utime(root / "releases" / fixture["sha256"], ns=(now, now))
    retain(retained, now_ns=now, protect_baseline=True)
    removed = retain(retained, now_ns=now + 49 * 3600 * 10**9, protect_baseline=True)
    if removed != 1 or rb.present(root / "releases" / old["sha256"]):
        raise ValueError("Obsolete hot baseline not pruned")
    if protected_baseline(root) != digest or mode.hashes(store / "releases" / old["sha256"]) != old["files"]:
        raise ValueError("Retention lost protected baseline")
    retry_seconds = round(time.monotonic() - start, 3)
    fallback = mode.apply(config, store, fixture, "auto")
    if fallback["to"] != digest or not fallback["changed"] or rb.output_snapshot(config, "module") != public["module"]:
        raise ValueError("Post-crash fallback failed")
    return {"checkpoint": point, "signal": "SIGKILL", "pin_after_kill": expected,
            "retry_changed": result["changed"], "retry_seconds": retry_seconds,
            "scratch_cleared": True, "obsolete_hot_removed": True,
            "old_cold_preserved": True, "new_pin_protected": True,
            "fallback": fallback}


def snapshot_files(root):
    # Strictly inspect prior private evidence; never follow links or hardlinks.
    journal.private_dir(root)
    result = {}
    for entry in root.rglob("*"):
        if entry.is_symlink() or entry.stat().st_uid != os.geteuid():
            raise ValueError("Unsafe evidence entry")
        if rb.directory(entry):
            continue
        result[str(entry.relative_to(root))] = journal.file_hash(entry)
    return result


def rehearsal(config, evidence, parent, points):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical prior rehearsal directory")
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    before = snapshot_files(evidence)
    original = deepcopy(config)
    original["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    store = evidence / "baseline-store"
    new = baseline.inspect(original, store)["sha256"]
    old_set = [p.name for p in (store / "releases").iterdir() if rb.DIGEST.fullmatch(p.name) and p.name != new]
    if len(old_set) != 1:
        raise ValueError("Expected exactly one previous baseline")
    old = old_set[0]
    rb.release(store, old, original)
    surrogate_set = [p.name for p in (evidence / "geobase/releases").iterdir()
                     if rb.DIGEST.fullmatch(p.name) and p.name not in (old, new)]
    if len(surrogate_set) != 1:
        raise ValueError("Expected exactly one historical surrogate")
    surrogate = surrogate_set[0]
    cache = deepcopy(config)
    cache["paths"]["output_geoip_path"] = str(evidence / "independent-cache/geobase/geoip.dat")
    state = read_json(evidence / "independent-cache/work/build-cache-maxmind-baseline.json")
    if state.get("outputs") != rb.output_snapshot(cache, "geoip") or state["outputs"]["geoip.dat"] != new:
        raise ValueError("Prior cache evidence mismatch")
    cases = []
    for point in points:
        print("Crash case: " + point, flush=True)
        budget = sum((evidence / name).stat().st_size for name in before)
        rb.require_space(config, "before crash fixture copy", [(parent, budget + rb.MIB)])
        work = Path(tempfile.mkdtemp(prefix="mmu-rotation-crash-", dir=parent))
        for name in ("geobase", "baseline-store", "independent-cache"):
            shutil.copytree(evidence / name, work / name)
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
        cold = work / "baseline-store"
        root = work / "geobase"
        journal.switch(local, old)
        pin = baseline.pin_active(local, cold)
        fixture = {"sha256": surrogate, "files": mode.hashes(root / "releases" / surrogate)}
        mode.apply(local, cold, fixture, "candidate", eligible=True)
        # Only disposable copies, after verifying the old pin is active and
        # B is selected. Force real hot/cold imports of C.
        shutil.rmtree(root / "releases" / new)
        shutil.rmtree(cold / "releases" / new)
        rb.fsync_dir(root / "releases")
        rb.fsync_dir(cold / "releases")
        if protected_baseline(root) != pin["sha256"]:
            raise ValueError("Fixture old pin invalid")
        result = exercise(local, cold, fixture, config, work / "independent-cache", new, point)
        result["workspace"] = str(work)
        cases.append(result)
    if snapshot_files(evidence) != before or any(rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Source evidence or production changed")
    return {"schema_version": 1, "scope": "isolated-pin-crash-retry",
            "old": old, "new": new, "surrogate": surrogate, "cases": cases,
            "source_unchanged": True, "evidence_unchanged": True,
            "promotion_authorized": False}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--point", choices=POINTS, action="append", required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"), args.point)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Rotation crash rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
