#!/usr/bin/env python3
"""Actual deletion and durable lease survival in an isolated historical fixture."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import sys
import time

import rehearse_module_transaction as rehearsal
import release_leases as leases
from geobase_release import dat_verification_scope
from split_publication_locks import SplitLocks

crash, module, life, rb = rehearsal.crash, rehearsal.module, rehearsal.life, rehearsal.rb
HOUR = 3600 * 10**9


def mutate(locks, operation):
    with locks.lock("prepare"), dat_verification_scope():
        return locks.commit(locks.capture(), operation)["result"]


def kill_acquire(locks, key, store, digest, point):
    root = life.isolated_root(locks.config, locks.store)
    def writer(checkpoint):
        child = SplitLocks(locks.config, locks.store)
        mutate(child, lambda: leases.acquire(root, key, store, digest, checkpoint=checkpoint))
    crash.kill(writer, point)


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point != "leases":
        raise ValueError("Expected lease lifecycle")
    root = life.isolated_root(config, store)
    pin = life.baseline.inspect(config, store)
    geo = rb.output_snapshot(config, "geoip")
    cold = crash.evidence_tools.snapshot_files(store)
    cache = crash.evidence_tools.snapshot_files(workspace)
    other = fixture["sha256"]
    # Deterministic isolated retention clock and ordering. Never change live
    # or historical evidence. Active A is newer than obsolete surrogate B.
    now = time.time_ns()
    os.utime(root / "releases" / other, ns=(now - 100 * HOUR, now - 100 * HOUR))
    os.utime(root / "releases" / pin["sha256"], ns=(now, now))
    locks = rehearsal.setup(config, store)
    old, old_hashes = module.coherent(locks, root)
    content = (root / "module.txt").read_bytes()
    first = mutate(locks, lambda: module.publish(locks, content + b"\n# lease test one\n"))["new"]
    latest = mutate(locks, lambda: module.publish(locks, content + b"\n# lease test two\n"))["new"]
    current = rb.output_snapshot(config, "module")
    retained = deepcopy(config)
    retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    clock = time.time_ns()
    prune = lambda at: mutate(locks, lambda: life.retention.run(
        retained, now_ns=at, protect_baseline=True, transactional=True))
    # No acknowledged lease before atomic registry rename.
    kill_acquire(locks, "geo-reader", "releases", other, "lease-preparing")
    if leases.load(root):
        raise ValueError("Uncommitted lease became visible")
    # After rename a dead owner cannot silently lose its durable hold.
    kill_acquire(locks, "geo-reader", "releases", other, "lease-committed")
    if leases.protected_sets(root)["releases"] != {other}:
        raise ValueError("Committed lease lost")
    if mutate(locks, lambda: leases.acquire(root, "geo-reader", "releases", other)):
        raise ValueError("Idempotent acquire changed registry")
    mutate(locks, lambda: leases.acquire(root, "module-reader", "module-releases", old))
    mutate(locks, lambda: leases.acquire(root, "second-reader", "module-releases", old))
    before = leases.load(root)
    # Emergency cannot depend on an explicit reader releasing its lease.
    emergency = locks.emergency(fixture)
    if leases.load(root) != before or emergency["fallback"]["decision"]["changed"]:
        raise ValueError("Emergency invalidated durable leases")
    if prune(clock) != 0 or prune(clock + 49 * HOUR) != 1:
        raise ValueError("Expected exactly one unleased deletion")
    state = life.retention.read_state(root / life.retention.STATE_NAME)
    if ("releases/" + other in state or "module-releases/" + old in state or
            not (root / "releases" / other).is_dir() or module.release(root, old)[1] != old_hashes or
            rb.present(root / "module-releases" / first)):
        raise ValueError("Leased release not protected")
    # One holder releasing a shared release must not unprotect it.
    mutate(locks, lambda: leases.release(root, "module-reader", "module-releases", old))
    if leases.protected_sets(root)["module-releases"] != {old}:
        raise ValueError("Remaining lease lost")
    if prune(clock + 50 * HOUR) != 0:
        raise ValueError("Shared leased release removed")
    mutate(locks, lambda: leases.release(root, "second-reader", "module-releases", old))
    mutate(locks, lambda: leases.release(root, "geo-reader", "releases", other))
    if leases.load(root) or prune(clock + 51 * HOUR) != 0:
        raise ValueError("Released lease did not enter fresh grace")
    # Interrupt the real deletion, with the registry still present and empty.
    def writer(checkpoint):
        child = SplitLocks(config, store)
        mutate(child, lambda: life.retention.run(retained, now_ns=clock + 100 * HOUR,
                     protect_baseline=True, transactional=True, checkpoint=checkpoint))
    crash.kill(writer, "delete-partial")
    if not life.retention.deletion_pending(root):
        raise ValueError("Expected interrupted deletion")
    recovered = locks.emergency(fixture)
    if recovered["fallback"]["startup"]["deletion_recovered"] != 1:
        raise ValueError("Expected recovery of one authorized deletion")
    if prune(clock + 100 * HOUR) != 1:
        raise ValueError("Expected remaining released deletion")
    if (rb.present(root / "releases" / other) or rb.present(root / "module-releases" / old) or
            leases.load(root) or rb.output_snapshot(config, "geoip") != geo or
            rb.output_snapshot(config, "module") != current or
            life.baseline.inspect(config, store) != pin or
            crash.evidence_tools.snapshot_files(store) != cold or
            crash.evidence_tools.snapshot_files(workspace) != cache):
        raise ValueError("Lease lifecycle final audit failed")
    life.retention.assert_no_deletion(root)
    life.retention.assert_no_handoff(root)
    life.journal.reject_orphans(root)
    if rb.present(root / life.journal.PENDING):
        raise ValueError("Journal remains")
    return {"scenario": point, "lease_sigkill": ["lease-preparing", "lease-committed"],
            "retention_sigkill": "delete-partial", "leased_protected": True,
            "shared_lease_protected": True, "fresh_grace": True, "registry_empty": True,
            "unleased_deleted": 1, "released_deleted": 2, "simulated_grace_hours": 49,
            "emergency": emergency, "deletion_recovery": recovered,
            "geoip_unchanged": True, "pin_unchanged": True, "module_unchanged": True,
            "cold_unchanged": True, "cache_unchanged": True, "journal_clear": True,
            "promotion_authorized": False}


def run(config, evidence, parent):
    report = crash.rehearsal(config, evidence, parent, "leases", exercise_fn=exercise)
    report["scope"] = "isolated-release-leases"
    return report


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = run(config, args.evidence, Path("/root"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
