#!/usr/bin/env python3
"""Real two-process lock rehearsal with historical MaxMind data only."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import multiprocessing
from pathlib import Path
import shutil
import sys
import tempfile

import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
from split_publication_locks import SplitLocks, StalePreparation, LockTimeout

rb, mode, baseline, journal = life.rb, life.mode, life.baseline, life.journal
TIMEOUT = 180


def receive(pipe):
    if not pipe.poll(TIMEOUT):
        raise TimeoutError("Child handshake timed out")
    return pipe.recv()


def exercise(config, store, fixture, source_config, workspace, digest):
    root = life.isolated_root(config, store)
    coordinator = SplitLocks(config, store)
    coordinator.initialize()
    pin = baseline.inspect(config, store)
    if (digest in (pin["sha256"], fixture["sha256"]) or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != fixture["sha256"]):
        raise ValueError("Expected distinct baseline, surrogate and prepared digest")
    module = rb.output_snapshot(config, "module")
    cache = evidence_tools.snapshot_files(workspace)
    ctx = multiprocessing.get_context("fork")
    parent, child = ctx.Pipe()

    def prepare_child():
        parent.close()
        try:
            locks = SplitLocks(config, store)
            with locks.lock("prepare"):
                token = locks.capture()
                child.send({"phase": "prepared", "generation": token["generation"]})
                if receive(child) != "commit":
                    raise ValueError("Unexpected parent command")
                def forbidden():
                    raise AssertionError("Stale operation executed")
                try:
                    locks.commit(token, forbidden)
                except StalePreparation:
                    child.send({"phase": "stale-rejected"})
                else:
                    raise ValueError("Stale preparation was permitted")
        finally:
            child.close()

    process = ctx.Process(target=prepare_child)
    process.start()
    child.close()
    try:
        ready = receive(parent)
        if ready != {"phase": "prepared", "generation": 0}:
            raise ValueError("Unexpected preparation token")
        try:
            with coordinator.lock("prepare", timeout=0):
                raise ValueError("Second preparation acquired live lock")
        except LockTimeout:
            pass
        fallback = coordinator.emergency(fixture)
        if (not process.is_alive() or fallback["generation"] != 1 or
                fallback["fallback"]["decision"]["from"] != fixture["sha256"] or
                fallback["fallback"]["decision"]["to"] != pin["sha256"] or
                not fallback["fallback"]["decision"]["changed"]):
            raise ValueError("Fallback did not complete during live preparation lease")
        before = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
        parent.send("commit")
        if receive(parent) != {"phase": "stale-rejected"}:
            raise ValueError("Stale publication not rejected")
        process.join(TIMEOUT)
        if process.exitcode != 0:
            raise ValueError("Preparation child failed")
        if ({k: rb.output_snapshot(config, k) for k in before} != before or
                baseline.inspect(config, store) != pin):
            raise ValueError("Stale commit modified public state")
    finally:
        parent.close()
        if process.is_alive():
            process.kill()
        process.join()
    # Replan after the fence. Historical prepared bytes only, no claim of
    # current-input provenance; this is the same handoff fixture as PR49.
    with coordinator.lock("prepare"):
        token = coordinator.capture()
        if token["generation"] != 1:
            raise ValueError("Unexpected fenced generation")
        fresh = coordinator.commit(token, lambda: life.handoff.handoff(
            config, store, source_config, workspace, digest))
    new_pin = baseline.inspect(config, store)
    if (fresh["generation"] != 2 or not fresh["result"]["changed"] or
            new_pin["sha256"] != digest or rb.output_snapshot(config, "geoip")["geoip.dat"] != digest or
            rb.output_snapshot(config, "module") != module or
            evidence_tools.snapshot_files(workspace) != cache or
            mode.hashes(store / "releases" / pin["sha256"]) != pin["files"] or
            mode.hashes(root / "releases" / pin["sha256"]) != pin["files"]):
        raise ValueError("Replanned commit postcondition failed")
    life.retention.assert_no_handoff(root)
    life.retention.assert_no_deletion(root)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Pending journal after commit")
    return {"old": pin["sha256"], "new": digest, "surrogate": fixture["sha256"],
            "fallback": fallback, "replanned_commit": fresh,
            "preparation_lock_exclusive": True, "fallback_while_prepare_held": True,
            "stale_commit_rejected": True, "stale_publication_unchanged": True,
            "active_pin_equal": True, "module_unchanged": True,
            "cache_unchanged": True, "old_preserved": True,
            "journal_clear": True, "promotion_authorized": False,
            "actual_builder_running": False}


def rehearsal(config, evidence, parent):
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical historical evidence")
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
        raise ValueError("Expected historical A/B/C")
    cache_cfg = life.independent_config(config, evidence / "independent-cache")
    state = life.retention.read_json(evidence / "independent-cache" / life.CACHE)
    if state["outputs"] != rb.output_snapshot(cache_cfg, "geoip") or state["outputs"]["geoip.dat"] != new:
        raise ValueError("Historical cache mismatch")
    rb.require_space(config, "before split-lock fixture copy", [(parent, sum(
        (evidence / name).stat().st_size for name in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-split-lock-", dir=parent))
    for name in ("geobase", "baseline-store", "independent-cache"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root, store = work / "geobase", work / "baseline-store"
    journal.switch(local, old[0])
    if baseline.pin_active(local, store)["sha256"] != old[0]:
        raise ValueError("Historical old pin setup failed")
    fixture = {"sha256": other[0], "files": mode.hashes(root / "releases" / other[0])}
    mode.apply(local, store, fixture, "candidate", eligible=True)
    print("Split locks: concurrent preparation lease and fallback", flush=True)
    result = exercise(local, store, fixture, config, work / "independent-cache", new)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-split-locks",
            "workspace": str(work), "source_unchanged": True, "evidence_unchanged": True,
            "production_integration": False, **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"))
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Split-lock rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
