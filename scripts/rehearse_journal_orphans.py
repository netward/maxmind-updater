#!/usr/bin/env python3
"""Real phase-boundary SIGKILL recovery in a fresh private publication copy."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_public_crash as journal
import rehearse_rotation_crash as evidence_tools
from release_retention import protected_baseline

rb = journal.rb
baseline = evidence_tools.baseline
POINTS = ("preparing-created", "preparing-partial", "preparing-ready",
          "version.json", "latest.json", "done-renamed", "done-partial")
PRE = set(POINTS[:3])
POST = {"latest.json", "done-renamed", "done-partial"}


def exercise(config, target, point):
    if point not in POINTS:
        raise ValueError("Unknown checkpoint")
    root = journal.root_for(config)
    before = rb.output_snapshot(config, "geoip")
    module = rb.output_snapshot(config, "module")
    previous = before["geoip.dat"]
    backup = journal.file_hash(root / "geoip.dat.bak")
    if previous == target:
        raise ValueError("Need distinct target")
    journal.kill_at(config, target, point)
    phase = journal.PREPARING if point in PRE else journal.DONE if point.startswith("done-") else journal.PENDING
    if not rb.present(root / phase):
        raise ValueError("Expected journal phase is absent")
    try:
        protected_baseline(root)
    except ValueError as exc:
        if "Unresolved publication journal" not in str(exc):
            raise
    else:
        raise ValueError("Retention guard allowed unresolved journal")
    start = time.monotonic()
    result = journal.recover(config)
    seconds = round(time.monotonic() - start, 3)
    expected = target if point in POST else previous
    action = ("discard-preparing" if point in PRE else
              "finish-cleanup" if point.startswith("done-") else
              "roll-forward" if point in POST else "rollback")
    if result != {"action": action, "sha256": expected}:
        raise ValueError("Unexpected phase recovery")
    if point not in POST and (rb.output_snapshot(config, "geoip") != before or
                              journal.file_hash(root / "geoip.dat.bak") != backup):
        raise ValueError("Precommit recovery changed endpoints")
    if point in POST and journal.file_hash(root / "geoip.dat.bak") != previous:
        raise ValueError("Committed backup mismatch")
    if rb.output_snapshot(config, "module") != module:
        raise ValueError("Module changed")
    if any(rb.present(root / name) for name in (journal.PREPARING, journal.PENDING, journal.DONE)):
        raise ValueError("Journal phase remained")
    if journal.recover(config) != {"action": "none", "sha256": expected}:
        raise ValueError("Recovery is not idempotent")
    return {"checkpoint": point, "signal": "SIGKILL", "phase": phase,
            "from": previous, "target": target, **result,
            "recovery_seconds": seconds, "retention_blocked": True,
            "journal_cleared": True, "idempotent": True, "module_unchanged": True}


def rehearsal(config, evidence, parent, target):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical prior rehearsal directory")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    source = deepcopy(config)
    source["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    prior = baseline.inspect(source, evidence / "baseline-store")
    if rb.output_snapshot(source, "geoip")["geoip.dat"] != prior["sha256"]:
        raise ValueError("Expected active pinned historical baseline")
    cases = []

    def switch(local, digest):
        root = journal.root_for(local)
        if cases:
            return journal.switch(local, digest)
        store = root.parent / "baseline-store"
        store.mkdir(mode=0o700)
        (store / "releases").mkdir(mode=0o700)
        pin = baseline.pin_active(local, store)
        if pin != prior:
            raise ValueError("Copied pin differs")
        initial = pin["sha256"]
        for point in POINTS:
            print("Journal crash case: " + point, flush=True)
            active = rb.output_snapshot(local, "geoip")["geoip.dat"]
            alternate = digest if active == initial else initial
            result = exercise(local, alternate, point)
            if baseline.inspect(local, store) != pin or protected_baseline(root) != initial:
                raise ValueError("Pin changed during journal recovery")
            result["pin_unchanged"] = True
            cases.append(result)
        if rb.output_snapshot(local, "geoip")["geoip.dat"] != digest:
            journal.switch(local, digest)
        return {"from": initial, "to": digest, "changed": True}

    report = rb.rehearse(source, parent, target, switch=switch)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source evidence or production changed")
    report.update(scope="isolated-publication-journal-orphans", cases=cases,
                  evidence_unchanged=True, production_unchanged=True)
    return report


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"), args.target)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Journal orphan rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
