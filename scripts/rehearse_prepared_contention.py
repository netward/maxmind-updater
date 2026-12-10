#!/usr/bin/env python3
"""Independent emergency contender while a real fenced prepared commit holds its lock."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
import multiprocessing as mp
import os
from pathlib import Path
import signal
import sys
import time

import rehearse_prepared_crash as crash
from geobase_release import dat_verification_scope
from split_publication_locks import SplitLocks

life, rb, mode = crash.life, crash.rb, crash.mode
prepared, baseline, journal = crash.prepared, crash.baseline, crash.journal
POINTS = ("commit", "rollback", "roll-forward")
KILLS = {"rollback": "journal-version.json", "roll-forward": "journal-latest.json"}


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point not in POINTS:
        raise ValueError("Invalid contention scenario")
    root = life.isolated_root(config, store)
    locks = SplitLocks(config, store)
    locks.initialize()
    old = baseline.inspect(config, store)
    module = rb.output_snapshot(config, "module")
    cache = crash.evidence_tools.snapshot_files(workspace)
    with locks.lock("prepare"):
        token = locks.capture()
        seal = prepared.seal_release(locks, token, source_config, workspace, digest)

    ctx = mp.get_context("fork")
    ready, release = ctx.Event(), ctx.Event()
    recv, send = ctx.Pipe(duplex=False)

    def publish():
        recv.close()
        child = SplitLocks(config, store)
        with child.lock("prepare"), dat_verification_scope() as profile:
            # Warm the child's own byte-hashed parse context before acquiring
            # publication lock, as in PR55. No inherited parent trust.
            prepared.check_seal(child, token, seal)
            _, previous = rb.release(store, old["sha256"], config)
            src, _ = rb.release(workspace / "geobase", digest,
                                life.independent_config(source_config, workspace))
            prepared.validate_build(src / "geoip.dat", config, src / "report.json", previous)

            def checkpoint(name):
                if name == "import-intent":
                    ready.set()
                    if not release.wait(180):
                        raise RuntimeError("Emergency contender did not arrive")
                if name == KILLS.get(point):
                    os.kill(os.getpid(), signal.SIGKILL)

            start = time.monotonic()
            result = child.commit(token, lambda: prepared.publish_sealed(
                child, token, seal, source_config, workspace, checkpoint=checkpoint))
            send.send({"commit": result, "seconds": time.monotonic() - start,
                       "verification": dict(profile)})
        send.close()

    proc = ctx.Process(target=publish)
    proc.start()
    send.close()
    contention = []
    try:
        if not ready.wait(180):
            raise RuntimeError("Commit did not reach durable intent")
        # Callback executes ONLY after a real failed nonblocking flock.
        # Release the child immediately, without artificial sleep or delay.
        def on_contended():
            contention.append(time.monotonic())
            release.set()

        emergency = locks.emergency(fixture, timeout=120, on_contended=on_contended)
        if len(contention) != 1 or emergency["lock_wait_seconds"] <= 0:
            raise ValueError("Publication lock contention not demonstrated")
        proc.join(30)
        expected_exit = 0 if point == "commit" else -signal.SIGKILL
        if proc.exitcode != expected_exit:
            raise RuntimeError("Unexpected writer exit: " + str(proc.exitcode))
        committed = recv.recv() if point == "commit" and recv.poll() else None
        if point == "commit" and (committed is None or
                committed["commit"]["generation"] != 1 or
                not committed["commit"]["result"]["changed"]):
            raise ValueError("Successful writer result missing")
    finally:
        release.set()
        if proc.is_alive():
            proc.kill()
        proc.join(30)
        recv.close()

    selected = old["sha256"] if point == "rollback" else digest
    recovery = None if point == "commit" else {"action": point, "sha256": selected}
    if (emergency["generation"] != 2 or emergency["prepared_recovery"] != recovery or
            emergency["fallback"]["decision"]["to"] != selected or
            emergency["fallback"]["decision"]["changed"] or
            emergency["fallback"]["build_invoked"] or emergency["fallback"]["new_prune_invoked"] or
            baseline.inspect(config, store)["sha256"] != selected or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != selected or
            rb.output_snapshot(config, "module") != module or
            crash.evidence_tools.snapshot_files(workspace) != cache or prepared.pending(locks)):
        raise ValueError("Contention recovery audit failed")
    for parent in (root, store):
        if mode.hashes(parent / "releases" / old["sha256"]) != old["files"]:
            raise ValueError("Old release changed")
    if point == "rollback":
        with locks.lock("prepare"):
            fresh = locks.capture()
            prepared.check_seal(locks, fresh, seal)
        for parent in (root, store):
            if rb.present(parent / "releases" / digest):
                raise ValueError("Rollback left imported release")
    else:
        for parent in (root, store):
            if mode.hashes(parent / "releases" / digest) != seal["files"]:
                raise ValueError("Committed copy changed")
    with locks.lock("publication"):
        if prepared.recover(locks) is not None:
            raise ValueError("Recovery not idempotent")
    life.retention.assert_no_handoff(root)
    life.retention.assert_no_deletion(root)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Journal remains")
    return {"scenario": point, "old": old["sha256"], "new": digest,
            "active": selected, "pin": selected, "writer_exit": expected_exit,
            "writer": committed, "emergency": emergency,
            "contention_proven": True, "separate_process": True,
            "lease_clear": True, "journal_clear": True, "idempotent": True,
            "cache_unchanged": True, "module_unchanged": True, "old_preserved": True,
            "sla_pass": emergency["elapsed_seconds"] <= 30,
            "promotion_authorized": False}


def rehearsal(config, evidence, parent, point):
    result = crash.rehearsal(config, evidence, parent, point, exercise_fn=exercise)
    result["scope"] = "isolated-prepared-commit-contention"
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
