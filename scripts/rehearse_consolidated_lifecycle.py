#!/usr/bin/env python3
"""End-to-end lifecycle of three known MaxMind releases on a private copy."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import isolated_publication_lifecycle as life
import rehearse_retention_crash as deletion
import rehearse_rotation_crash as evidence_tools
from build_cache import fingerprint, geoip_inputs

rb, mode, baseline, journal, retention = life.rb, life.mode, life.baseline, life.journal, life.retention


def rehearsal(config, source, evidence, parent):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical historical rehearsal directory")
    evidence_before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    mark = fingerprint(config, "geoip", geoip_inputs(source, config))
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    prior = baseline.inspect(historical, evidence / "baseline-store")
    new = prior["sha256"]
    if live["geoip"]["geoip.dat"] != new:
        raise ValueError("Current MaxMind changed since PR43; use refreshed three-release evidence")
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != new]
    other = [p.name for p in (evidence / "geobase/releases").iterdir()
             if rb.DIGEST.fullmatch(p.name) and p.name not in [new, *old]]
    if len(old) != 1 or len(other) != 1:
        raise ValueError("Expected three known MaxMind releases")
    old, other = old[0], other[0]
    rb.require_space(config, "before consolidated fixture copy", [(parent, sum(
        (evidence / name).stat().st_size for name in evidence_before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-lifecycle-", dir=parent))
    for name in ("geobase", "baseline-store"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root = work / "geobase"
    store = work / "baseline-store"
    module = rb.output_snapshot(local, "module")
    journal.switch(local, old)
    old_pin = baseline.pin_active(local, store)
    fixture = {"sha256": other, "files": mode.hashes(root / "releases" / other)}
    mode.apply(local, store, fixture, "candidate", eligible=True)
    # Same workspace: restart from a real uncommitted publication journal,
    # then refresh, rotate, hit, interrupt retention and fall back.
    print("Lifecycle: startup with killed publication", flush=True)
    journal.kill_at(local, old, "version.json")
    print("Lifecycle: real independent refresh and rotation", flush=True)
    first = life.refresh(local, store, fixture, source, config, eligible=True)
    if (first["startup"]["journal"] != {"action": "rollback", "sha256": other} or
            not first["build"]["rebuilt"] or first["build"]["sha256"] != new or
            not first["rotation"] or not first["rotation"]["changed"] or
            first["rotation"]["old"] != old or first["rotation"]["new"] != new or
            first["decision"]["changed"]):
        raise ValueError("Consolidated refresh/rotation failed")
    print("Lifecycle: repeat refresh", flush=True)
    second = life.refresh(local, store, fixture, source, config, eligible=True)
    if second["build"]["rebuilt"] or second["rotation"] is not None or second["decision"]["changed"]:
        raise ValueError("Consolidated cache hit failed")
    print("Lifecycle: interrupt transactional retention", flush=True)
    local["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    now = max(time.time_ns(), *(p.stat().st_mtime_ns for p in (root / "releases").iterdir())) + deletion.HOUR
    os.utime(root / "releases" / other, ns=(now, now))
    if retention.run(local, now_ns=now, protect_baseline=True, transactional=True):
        raise ValueError("Unexpected deletion on first observation")
    deletion.kill_at(local, now + 49 * deletion.HOUR, "delete-partial")
    cache_before = evidence_tools.snapshot_files(work / "independent-cache")
    print("Lifecycle: recover deletion and fallback without build", flush=True)
    restored = life.fallback(local, store, fixture)
    if (restored["startup"]["deletion_recovered"] != 1 or
            restored["startup"]["journal"]["action"] != "none" or
            not restored["decision"]["changed"] or restored["decision"]["to"] != new or
            rb.present(root / "releases" / old)):
        raise ValueError("Consolidated retention recovery/fallback failed")
    if retention.run(local, now_ns=now + 49 * deletion.HOUR,
                     protect_baseline=True, transactional=True) != 0:
        raise ValueError("Post-recovery retention is not idempotent")
    final = life.audit(local, store, source, config)
    if (final["pin"] != new or final["active"] != new or
            mode.hashes(store / "releases" / old) != old_pin["files"] or
            rb.output_snapshot(local, "module") != module or
            evidence_tools.snapshot_files(work / "independent-cache") != cache_before or
            evidence_tools.snapshot_files(evidence) != evidence_before or
            fingerprint(config, "geoip", geoip_inputs(source, config)) != mark or
            any(rb.output_snapshot(config, k) != v for k, v in live.items())):
        raise ValueError("Lifecycle final audit failed")
    return {"schema_version": 1, "scope": "isolated-consolidated-lifecycle",
            "workspace": str(work), "old": old, "pin": new, "surrogate": other,
            "refresh": first, "repeat": second, "fallback": restored, "audit": final,
            "old_hot_removed": True, "old_cold_preserved": True,
            "cache_unchanged_during_fallback": True, "module_unchanged": True,
            "source_unchanged": True, "evidence_unchanged": True,
            "promotion_authorized": False, "production_integration": False}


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
        parser.exit(1, f"Consolidated lifecycle rejected: {exc}\n")


if __name__ == "__main__":
    main()
