#!/usr/bin/env python3
"""Real SIGKILL on the enrolled module writer with historical GeoIP fixtures."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time

import rehearse_prepared_crash as crash
import module_transaction as module
from publication_authority import module_pending
from split_publication_locks import SplitLocks, StalePreparation

life, rb, journal, baseline = crash.life, crash.rb, crash.journal, crash.baseline
POINTS = ("import-partial", "intent-preparing", "intent-committed",
          "module.txt", "module.txt.sha256", "module-latest.json", "before-cleanup")
POST = {"module-latest.json", "before-cleanup"}
PRE = {"import-partial", "intent-preparing"}


def setup(config, store):
    locks = SplitLocks(config, store)
    locks.initialize()
    if not locks.enable_authority():
        raise ValueError("Expected unenrolled test fixture")
    return locks


def kill_publish(locks, content, point):
    with locks.lock("prepare"):
        token = locks.capture()
    def writer(checkpoint):
        child = SplitLocks(locks.config, locks.store)
        with child.lock("prepare"):
            child.commit(token, lambda: module.publish(child, content, checkpoint=checkpoint))
    crash.kill(writer, point)
    return token


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point not in POINTS:
        raise ValueError("Invalid module checkpoint")
    root = life.isolated_root(config, store)
    locks = setup(config, store)
    geo = rb.output_snapshot(config, "geoip")
    pin = baseline.inspect(config, store)
    cache = crash.evidence_tools.snapshot_files(workspace)
    old, old_hashes = module.coherent(locks, root)
    content = (root / "module.txt").read_bytes() + b"\n# isolated module transaction rehearsal\n"
    new = hashlib.sha256(content).hexdigest()
    start = time.monotonic()
    token = kill_publish(locks, content, point)
    kill_seconds = round(time.monotonic() - start, 3)
    if not module_pending(root):
        raise ValueError("Module intent or scratch missing after kill")
    retained = deepcopy(config)
    retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    # Capture must reject before hashing possibly mixed module endpoints.
    with locks.lock("prepare"):
        try:
            locks.capture()
        except ValueError as exc:
            if "Unresolved module publication" not in str(exc):
                raise
        else:
            raise ValueError("Pending module allowed capture")
    try:
        life.retention.run(retained, protect_baseline=True, transactional=True)
    except ValueError as exc:
        if "authority required" not in str(exc):
            raise
    else:
        raise ValueError("Retention bypassed authority")
    emergency = locks.emergency(fixture)
    selected = new if point in POST else old
    action = "roll-forward" if point in POST else ("discard-preparing" if point in PRE else "rollback")
    if (emergency["generation"] != 3 or
            emergency["module_recovery"] != {"action": action, "sha256": selected} or
            emergency["prepared_recovery"] is not None or
            emergency["fallback"]["decision"]["changed"] or
            module.coherent(locks, root)[0] != selected or module_pending(root)):
        raise ValueError("Module emergency postcondition failed")
    if selected == old and module.flat(root) != old_hashes:
        raise ValueError("Module rollback bytes changed")
    with locks.lock("prepare"):
        try:
            locks.commit(token, lambda: module.publish(locks, content))
        except StalePreparation:
            pass
        else:
            raise ValueError("Stale module token accepted")
        retry = None
        if point not in POST:
            fresh = locks.capture()
            retry = locks.commit(fresh, lambda: module.publish(locks, content))
            if retry["generation"] != 4 or not retry["result"]["changed"]:
                raise ValueError("Module retry failed")
        fresh = locks.capture()
        before = crash.evidence_tools.snapshot_files(root)
        noop = locks.commit(fresh, lambda: module.publish(locks, content))
        if noop["result"]["changed"] or crash.evidence_tools.snapshot_files(root) != before:
            raise ValueError("Same module commit changed bytes")
    if (module.coherent(locks, root)[0] != new or
            module.release(root, old)[1] != old_hashes or
            rb.output_snapshot(config, "geoip") != geo or
            baseline.inspect(config, store) != pin or
            crash.evidence_tools.snapshot_files(workspace) != cache or module_pending(root)):
        raise ValueError("Module final audit failed")
    journal.reject_orphans(root)
    life.retention.assert_no_handoff(root)
    life.retention.assert_no_deletion(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("GeoIP journal remains")
    return {"checkpoint": point, "signal": "SIGKILL", "kill_seconds": kill_seconds,
            "old": old, "new": new, "recovered": selected, "active_module": new,
            "action": action, "emergency": emergency, "retry": retry, "noop": noop,
            "geoip_unchanged": True, "pin_unchanged": True, "cache_unchanged": True,
            "old_preserved": True, "writer_blocked": True, "retention_blocked": True,
            "stale_rejected": True, "module_clear": True, "journal_clear": True,
            "idempotent": True, "promotion_authorized": False}


def rehearsal(config, evidence, parent, point):
    result = crash.rehearsal(config, evidence, parent, point, exercise_fn=exercise)
    result["scope"] = "isolated-durable-module"
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--point", choices=POINTS, required=True)
    args = parser.parse_args()
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            result = rehearsal(config, args.evidence, Path("/root"), args.point)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
