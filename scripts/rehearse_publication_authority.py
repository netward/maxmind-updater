#!/usr/bin/env python3
"""Exercise opt-in writer authority on copied historical releases."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_prepared_crash as crash
from geobase_release import publish, dat_verification_scope
from generate_module import publish_module
from publication_authority import marker
from split_publication_locks import SplitLocks, StalePreparation

life, rb, mode = crash.life, crash.rb, crash.mode
prepared, baseline, journal = crash.prepared, crash.baseline, crash.journal


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point != "authority":
        raise ValueError("Expected authority scenario")
    root = life.isolated_root(config, store)
    locks = SplitLocks(config, store)
    locks.initialize()
    old = baseline.inspect(config, store)
    module = rb.output_snapshot(config, "module")
    retained = deepcopy(config)
    retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    with locks.lock("prepare"):
        stale = locks.capture()
    if not locks.enable_authority() or locks.enable_authority():
        raise ValueError("Authority activation not idempotent")
    src = workspace / "geobase/releases" / digest
    before = crash.evidence_tools.snapshot_files(root)
    cold = crash.evidence_tools.snapshot_files(store)
    cache = crash.evidence_tools.snapshot_files(workspace)
    blocked = []
    attempts = {
        "legacy_geoip": lambda: publish(src / "geoip.dat", root / "geoip.dat", config, src / "report.json"),
        "legacy_module": lambda: publish_module(b"changed", root, config),
        "legacy_switch": lambda: rb.switch_isolated(config, fixture["sha256"]),
        "journal_switch": lambda: journal.switch(config, fixture["sha256"]),
        "journal_recovery": lambda: journal.recover(config, _handoff=True),
        "baseline_pin": lambda: baseline.pin_active(config, store),
        "baseline_restore": lambda: baseline.restore_release(config, store),
        "rotation": lambda: life.rotation.rotate(config, store, fixture, source_config, workspace, digest),
        "handoff": lambda: life.handoff.handoff(config, store, source_config, workspace, digest),
        "handoff_recovery": lambda: life.handoff.recover(config, store),
        "retention": lambda: life.retention.run(retained, protect_baseline=True, transactional=True),
        "retention_recovery": lambda: life.retention.recover_pending(retained),
        "direct_release_copy": lambda: rb.copy_release(src, root / "releases" / digest, rb.GEO_FILES),
    }
    for name, operation in attempts.items():
        try:
            operation()
        except ValueError as exc:
            if "authority required" not in str(exc) and "Legacy writer forbidden" not in str(exc):
                raise
            blocked.append(name)
        else:
            raise ValueError("Writer bypass: " + name)
    # A bare lock is not a fenced authorization.
    with locks.lock("publication"):
        try:
            journal.switch(config, fixture["sha256"])
        except ValueError as exc:
            if "authority required" not in str(exc):
                raise
        else:
            raise ValueError("Bare lock allowed mutation")
    with locks.lock("prepare"), dat_verification_scope():
        try:
            locks.commit(stale, lambda: journal.switch(config, fixture["sha256"]))
        except StalePreparation:
            pass
        else:
            raise ValueError("Pre-enrollment token accepted")
        token = locks.capture()
        seal = prepared.seal_release(locks, token, source_config, workspace, digest)
        if (crash.evidence_tools.snapshot_files(root) != before or
                crash.evidence_tools.snapshot_files(store) != cold):
            raise ValueError("Rejected operation changed stores")
        start = time.monotonic()
        result = locks.commit(token, lambda: prepared.publish_sealed(
            locks, token, seal, source_config, workspace))
        commit_seconds = round(time.monotonic() - start, 3)
    if result["generation"] != 2 or not result["result"]["changed"]:
        raise ValueError("Authorized commit failed")
    with locks.lock("prepare"):
        fresh = locks.capture()
        retention = locks.commit(fresh, lambda: life.retention.run(
            retained, protect_baseline=True, transactional=True))
    emergency = locks.emergency(fixture)
    if (retention["generation"] != 3 or emergency["generation"] != 4 or
            emergency["fallback"]["decision"]["to"] != digest or
            baseline.inspect(config, store)["sha256"] != digest or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != digest or
            rb.output_snapshot(config, "module") != module or
            crash.evidence_tools.snapshot_files(workspace) != cache or
            marker(root) is None or prepared.pending(locks)):
        raise ValueError("Authority final audit failed")
    for parent in (root, store):
        if mode.hashes(parent / "releases" / old["sha256"]) != old["files"]:
            raise ValueError("Old baseline changed")
        if mode.hashes(parent / "releases" / digest) != seal["files"]:
            raise ValueError("New release changed")
    journal.reject_orphans(root)
    life.retention.assert_no_handoff(root)
    life.retention.assert_no_deletion(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Journal remains")
    return {"scenario": point, "blocked_writers": blocked, "bare_lock_rejected": True,
            "stale_rejected": True, "rejected_stores_unchanged": True,
            "authority_enabled": True, "commit": result, "commit_seconds": commit_seconds,
            "retention": retention, "emergency": emergency, "active": digest, "pin": digest,
            "old_preserved": True, "module_unchanged": True, "cache_unchanged": True,
            "journal_clear": True, "lease_clear": True, "promotion_authorized": False}


def rehearsal(config, evidence, parent):
    result = crash.rehearsal(config, evidence, parent, "authority", exercise_fn=exercise)
    result["scope"] = "isolated-publication-authority"
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            result = rehearsal(config, args.evidence, Path("/root"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
