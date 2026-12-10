#!/usr/bin/env python3
"""Fresh active MaxMind refresh, on an isolated copy with real current CSVs."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
from build_cache import BUILDER, fingerprint, geoip_inputs
from geobase_release import dat_verification_scope

rb, mode, baseline, journal, retention = life.rb, life.mode, life.baseline, life.journal, life.retention


def checked_refresh(config, store, fixture, source, source_config, expected, *, builder=BUILDER):
    root = life.isolated_root(config, store)
    pin = baseline.inspect(config, store)
    old = pin["sha256"]
    if expected in (old, fixture["sha256"]) or not rb.DIGEST.fullmatch(expected):
        raise ValueError("Fresh refresh requires distinct new MaxMind digest")
    if rb.output_snapshot(config, "geoip")["geoip.dat"] != old:
        raise ValueError("Expected active pinned MaxMind")
    workspace = root.parent / "independent-cache"
    if rb.present(workspace) or any(rb.present(p / "releases" / expected) for p in (root, store)):
        raise ValueError("Fresh refresh requires absent cache and new hot/cold copies")
    module = rb.output_snapshot(config, "module")
    surrogate = mode.hashes(root / "releases" / fixture["sha256"])
    if surrogate != fixture["files"]:
        raise ValueError("Historical surrogate differs")
    start = time.monotonic()
    print("Fresh active refresh: build and handoff", flush=True)
    with dat_verification_scope() as first_profile:
        first = life.refresh(config, store, fixture, source, source_config,
                             eligible=False, builder=builder)
    first_seconds = round(time.monotonic() - start, 3)
    rotation = first["rotation"]
    decision = first["decision"]
    if (not first["build"]["rebuilt"] or first["build"]["sha256"] != expected or
            not first["cache_verified"] or not rotation or not rotation["changed"] or
            rotation["old"] != old or rotation["new"] != expected or
            not rotation["old_preserved"] or not rotation["hot_cold_equal"] or
            decision["selected_mode"] != "maxmind" or decision["from"] != expected or
            decision["to"] != expected or decision["changed"] or
            first["startup"]["journal"]["sha256"] != old or first["startup"]["pin"] != old or
            journal.file_hash(root / "geoip.dat.bak") != old):
        raise ValueError("Fresh active handoff postcondition failed")
    new_pin = baseline.inspect(config, store)
    if new_pin["sha256"] != expected or any(
            mode.hashes(p / "releases" / expected) != new_pin["files"] for p in (root, store)):
        raise ValueError("Fresh hot/cold staging mismatch")
    public_before = evidence_tools.snapshot_files(root)
    cold_before = evidence_tools.snapshot_files(store)
    cache_before = evidence_tools.snapshot_files(workspace)
    print("Fresh active refresh: repeat with verified cache", flush=True)
    start = time.monotonic()
    with dat_verification_scope() as repeat_profile:
        repeat = life.refresh(config, store, fixture, source, source_config,
                              eligible=False, builder=builder)
    repeat_seconds = round(time.monotonic() - start, 3)
    if (repeat["build"]["rebuilt"] or repeat["build"]["sha256"] != expected or
            repeat["rotation"] is not None or not repeat["cache_verified"] or
            repeat["decision"]["selected_mode"] != "maxmind" or
            repeat["decision"]["from"] != expected or repeat["decision"]["to"] != expected or
            repeat["decision"]["changed"] or
            evidence_tools.snapshot_files(root) != public_before or
            evidence_tools.snapshot_files(store) != cold_before or
            evidence_tools.snapshot_files(workspace) != cache_before):
        raise ValueError("Repeated fresh refresh mutated verified state")
    print("Fresh active refresh: final audit", flush=True)
    audit = life.audit(config, store, source, source_config, builder=builder)
    if (audit["active"] != expected or audit["pin"] != expected or
            not audit["cache_verified"] or not audit["journal_clear"] or not audit["retention_clear"] or
            retention.handoff_pending(root) or baseline.inspect(config, store) != new_pin or
            rb.output_snapshot(config, "module") != module or
            mode.hashes(root / "releases" / fixture["sha256"]) != surrogate or any(
                mode.hashes(p / "releases" / old) != pin["files"] for p in (root, store))):
        raise ValueError("Fresh active refresh final audit failed")
    return {"old": old, "new": expected, "surrogate": fixture["sha256"],
            "refresh": first, "repeat": repeat, "audit": audit,
            "refresh_seconds": first_seconds, "repeat_seconds": repeat_seconds,
            "verification": {"refresh": first_profile, "repeat": repeat_profile},
            "empty_cache_at_start": True, "new_hot_cold_absent_at_start": True,
            "old_hot_cold_preserved": True, "new_hot_cold_equal": True,
            "repeat_bytewise_unchanged": True, "module_unchanged": True,
            "surrogate_unchanged": True, "handoff_clear": True,
            "promotion_authorized": False}


def rehearsal(config, source, evidence, parent, *, builder=BUILDER):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical PR43 evidence")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    inputs = geoip_inputs(source, config)
    inputs["builder"] = Path(builder)
    mark = fingerprint(config, "geoip", inputs)
    expected = live["geoip"]["geoip.dat"]
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    historical_pin = baseline.inspect(historical, evidence / "baseline-store")
    prior = historical_pin["sha256"]
    old_set = [p.name for p in (evidence / "baseline-store/releases").iterdir()
               if rb.DIGEST.fullmatch(p.name) and p.name != prior]
    if len(old_set) != 1:
        raise ValueError("Expected one previous historical baseline")
    old = old_set[0]
    others = [p.name for p in (evidence / "geobase/releases").iterdir()
              if rb.DIGEST.fullmatch(p.name) and p.name not in (old, prior)]
    if len(others) != 1 or expected in (old, others[0]):
        raise ValueError("Expected distinct current MaxMind and historical A/B")
    other = others[0]
    for digest in (old, prior):
        hot, _ = rb.release(evidence / "geobase", digest, historical)
        cold, _ = rb.release(evidence / "baseline-store", digest, historical)
        if mode.hashes(hot) != mode.hashes(cold):
            raise ValueError("Historical hot/cold mismatch")
    rb.require_space(config, "before fresh active fixture copy", [(parent, sum(
        (evidence / name).stat().st_size for name in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-fresh-active-", dir=parent))
    print("Fresh active refresh: workspace " + str(work), flush=True)
    for name in ("geobase", "baseline-store"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root, store = work / "geobase", work / "baseline-store"
    journal.switch(local, old)
    pin = baseline.pin_active(local, store)
    if pin["sha256"] != old:
        raise ValueError("Historical baseline setup failed")
    # Retain historical C in separate private seed directories, never delete
    # source evidence. Force new hot/cold staging even if current DAT == C.
    (root / "releases" / prior).rename(work / "seed-hot")
    (store / "releases" / prior).rename(work / "seed-cold")
    rb.fsync_dir(root / "releases")
    rb.fsync_dir(store / "releases")
    rb.fsync_dir(work)
    fixture = {"sha256": other, "files": mode.hashes(root / "releases" / other)}
    result = checked_refresh(local, store, fixture, source, config, expected, builder=builder)
    if (evidence_tools.snapshot_files(evidence) != before or
            fingerprint(config, "geoip", inputs) != mark or
            any(rb.output_snapshot(config, k) != v for k, v in live.items())):
        raise ValueError("Fresh active refresh source/evidence changed")
    return {"schema_version": 1, "scope": "isolated-fresh-active-refresh",
            "workspace": str(work), "historical_pin": prior,
            "input_fingerprint": mark, "current_live_digest": expected,
            "source_unchanged": True, "evidence_unchanged": True,
            "production_integration": False, **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, source, args.evidence, Path("/root"))
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Fresh active refresh rejected: {exc}\n")


if __name__ == "__main__":
    main()
