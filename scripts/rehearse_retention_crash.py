#!/usr/bin/env python3
"""Isolated interrupted retention: verified historical three-release evidence."""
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

import rehearse_rotation_crash as evidence_tools
import release_retention as retention

rb, mode, baseline, journal = (evidence_tools.rb, evidence_tools.mode,
                              evidence_tools.baseline, evidence_tools.journal)
HOUR = 3600 * 10**9
POINTS = ("intent-preparing", "intent-committed", "quarantined",
          "delete-partial", "trash-removed")


def kill_at(config, now, point):
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            retention.run(config, now_ns=now, protect_baseline=True,
                          transactional=True, checkpoint=checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Retention child did not reach checkpoint")


def exercise(config, store, fixture, obsolete, point):
    if point not in POINTS:
        raise ValueError("Unknown retention checkpoint")
    root = journal.root_for(config)
    pin = baseline.inspect(config, store)
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    if len({pin["sha256"], fixture["sha256"], obsolete}) != 3 or public["geoip"]["geoip.dat"] != fixture["sha256"]:
        raise ValueError("Expected pinned baseline, active surrogate and obsolete release")
    old_hashes = mode.hashes(store / "releases" / obsolete)
    entry = root / "releases" / obsolete
    trash = entry.with_name(retention.TRASH + obsolete)
    if mode.hashes(entry) != old_hashes:
        raise ValueError("Obsolete hot/cold mismatch")
    cfg = deepcopy(config)
    cfg["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    now = max(time.time_ns(), *(p.stat().st_mtime_ns for p in (root / "releases").iterdir())) + HOUR
    os.utime(root / "releases" / fixture["sha256"], ns=(now, now))
    kwargs = {"protect_baseline": True, "transactional": True}
    if retention.run(cfg, now_ns=now, **kwargs) != 0:
        raise ValueError("First observation deleted a release")
    kill_at(cfg, now + 49 * HOUR, point)
    pre = point in POINTS[:2]
    if rb.present(entry) != pre or rb.present(trash) != (point in ("quarantined", "delete-partial")):
        raise ValueError("Unexpected killed retention phase")
    if rb.present(root / retention.PREP) != (point == "intent-preparing") or rb.present(root / retention.INTENT) != (point != "intent-preparing"):
        raise ValueError("Unexpected intent phase")
    if retention.protected_baseline(root) != pin["sha256"] or any(
            rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Crash damaged protected publication")
    for operation in (lambda: mode.plan(config, store, fixture, "auto"),
                      lambda: journal.switch(config, pin["sha256"])):
        try:
            operation()
        except ValueError as exc:
            if "Unresolved retention deletion" not in str(exc):
                raise
        else:
            raise ValueError("Writer did not reject pending retention")
    start = time.monotonic()
    if retention.run(cfg, now_ns=now + 49 * HOUR, **kwargs) != 1:
        raise ValueError("Retry did not complete one deletion")
    seconds = round(time.monotonic() - start, 3)
    retention.assert_no_deletion(root)
    if rb.present(entry) or rb.present(trash) or mode.hashes(store / "releases" / obsolete) != old_hashes:
        raise ValueError("Obsolete release cleanup or independent preservation failed")
    if retention.run(cfg, now_ns=now + 49 * HOUR, **kwargs) != 0:
        raise ValueError("Retention retry is not idempotent")
    if baseline.inspect(config, store) != pin or retention.protected_baseline(root) != pin["sha256"] or any(
            rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Retention altered protected state")
    fallback = mode.apply(config, store, fixture, "auto")
    if fallback["to"] != pin["sha256"] or not fallback["changed"] or rb.output_snapshot(config, "module") != public["module"]:
        raise ValueError("Fallback failed")
    return {"checkpoint": point, "signal": "SIGKILL", "retry_seconds": seconds,
            "source_present_after_kill": pre, "obsolete_hot_removed": True,
            "old_cold_preserved": True, "pin_unchanged": True, "module_unchanged": True,
            "writers_blocked": True, "intent_cleared": True, "idempotent": True,
            "fallback": fallback}


def rehearsal(config, evidence, parent, points):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical prior rehearsal directory")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    original = deepcopy(config)
    original["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    pin = baseline.inspect(original, evidence / "baseline-store")
    new = pin["sha256"]
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != new]
    other = [p.name for p in (evidence / "geobase/releases").iterdir()
             if rb.DIGEST.fullmatch(p.name) and p.name not in [new, *old]]
    if len(old) != 1 or len(other) != 1:
        raise ValueError("Expected three known MaxMind releases")
    old, other = old[0], other[0]
    rb.release(evidence / "baseline-store", old, original)
    cache = deepcopy(config)
    cache["paths"]["output_geoip_path"] = str(evidence / "independent-cache/geobase/geoip.dat")
    state = retention.read_json(evidence / "independent-cache/work/build-cache-maxmind-baseline.json")
    if state["outputs"] != rb.output_snapshot(cache, "geoip") or state["outputs"]["geoip.dat"] != new:
        raise ValueError("Prior independent cache mismatch")
    cases = []
    for point in points:
        print("Retention crash case: " + point, flush=True)
        rb.require_space(config, "before retention fixture copy", [(parent, sum(
            (evidence / name).stat().st_size for name in before) + rb.MIB)])
        work = Path(tempfile.mkdtemp(prefix="mmu-retention-crash-", dir=parent))
        for name in ("geobase", "baseline-store", "independent-cache"):
            shutil.copytree(evidence / name, work / name)
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
        store = work / "baseline-store"
        fixture = {"sha256": other, "files": mode.hashes(work / "geobase/releases" / other)}
        mode.apply(local, store, fixture, "candidate", eligible=True)
        cache_before = evidence_tools.snapshot_files(work / "independent-cache")
        result = exercise(local, store, fixture, old, point)
        if evidence_tools.snapshot_files(work / "independent-cache") != cache_before:
            raise ValueError("Independent cache changed")
        result.update(workspace=str(work), cache_unchanged=True)
        cases.append(result)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-transactional-retention",
            "old": old, "pin": new, "surrogate": other, "cases": cases,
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
                report = rehearsal(config, args.evidence, Path("/root"), args.point)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Retention crash rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
