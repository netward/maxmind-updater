#!/usr/bin/env python3
"""Real independent build overlapping emergency fallback in a private copy."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
from split_publication_locks import SplitLocks, StalePreparation, LockTimeout
from build_cache import BUILDER, fingerprint, geoip_inputs

rb, mode, baseline, journal = life.rb, life.mode, life.baseline, life.journal
TIMEOUT = 600


def receive(pipe):
    if not pipe.poll(TIMEOUT):
        raise TimeoutError("Concurrent build handshake timed out")
    return pipe.recv()


def cpu_ticks(pid):
    # Linux proc stat: utime/stime plus already waited child CPU.
    # This is observed process-family accounting, not an instantaneous
    # CPU usage measurement of still-running converter subprocesses.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return sum(int(fields[i]) for i in (11, 12, 13, 14))


def input_mark(source, config, builder):
    inputs = geoip_inputs(source, config)
    inputs["builder"] = Path(builder)
    return fingerprint(config, "geoip", inputs)


def overlap_seconds(build_start, build_end, fallback_start, fallback_end):
    return max(0.0, min(build_end, fallback_end) - max(build_start, fallback_start))


def exercise(config, store, fixture, source, source_config, expected, *, builder=BUILDER):
    root = life.isolated_root(config, store)
    pin = baseline.inspect(config, store)
    old = pin["sha256"]
    if (expected in (old, fixture["sha256"]) or not rb.DIGEST.fullmatch(expected) or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != fixture["sha256"]):
        raise ValueError("Expected distinct current MaxMind and active historical surrogate")
    workspace = root.parent / "independent-cache"
    if rb.present(workspace) or any(rb.present(p / "releases" / expected) for p in (root, store)):
        raise ValueError("Expected empty cache and absent target releases")
    module = rb.output_snapshot(config, "module")
    mark = input_mark(source, source_config, builder)
    coordinator = SplitLocks(config, store)
    coordinator.initialize()
    ctx = multiprocessing.get_context("fork")
    parent, child = ctx.Pipe()

    def prepare_child():
        parent.close()
        try:
            locks = SplitLocks(config, store)
            with locks.lock("prepare"):
                token = locks.capture()
                if token["generation"] != 0:
                    raise ValueError("Expected generation zero")
                workspace.mkdir(mode=0o700)
                phases = {}
                def checkpoint(name):
                    phases[name] = time.monotonic()
                    if name == "invalidated":
                        child.send({"phase": "build-miss", "started": phases[name]})
                started = time.monotonic()
                built = life.run_independent_geoip(source, source_config, workspace,
                                                   builder=builder, checkpoint=checkpoint)
                ended = time.monotonic()
                digest = life.verify_cache(source, source_config, workspace, builder=builder)
                if (not built["rebuilt"] or digest != expected or built["sha256"] != digest or
                        input_mark(source, source_config, builder) != mark or
                        not {"invalidated", "asn-generated", "converter-finished", "after-cache"} <= phases.keys()):
                    raise ValueError("Fresh concurrent build does not match current inputs/live digest")
                child.send({"phase": "built", "build": built, "started": started,
                            "ended": ended, "checkpoints": phases})
                if receive(child) != "stale":
                    raise ValueError("Unexpected stale-test command")
                def forbidden():
                    raise AssertionError("Stale operation executed")
                try:
                    locks.commit(token, forbidden)
                except StalePreparation:
                    child.send({"phase": "stale-rejected"})
                else:
                    raise ValueError("Stale preparation was permitted")
                if receive(child) != "replan":
                    raise ValueError("Unexpected replan command")
                fresh = locks.capture()
                if fresh["generation"] != 1 or fresh["pin"] != pin or fresh["geoip"]["geoip.dat"] != old:
                    raise ValueError("Unexpected state after fallback")
                # Revalidate provenance before entering publication lock, and
                # again inside commit. Legacy source lock is held for this
                # isolated rehearsal; immutable source leases are next gate.
                hit = life.run_independent_geoip(source, source_config, workspace, builder=builder)
                if hit != {"rebuilt": False, "sha256": expected}:
                    raise ValueError("Replan must reuse fresh verified build")
                def commit():
                    if (input_mark(source, source_config, builder) != mark or
                            life.verify_cache(source, source_config, workspace, builder=builder) != expected):
                        raise ValueError("Prepared input provenance changed")
                    return life.handoff.handoff(config, store, source_config, workspace, expected)
                start = time.monotonic()
                result = locks.commit(fresh, commit)
                child.send({"phase": "committed", "commit": result, "cache_hit": hit,
                            "commit_seconds": round(time.monotonic() - start, 3)})
        finally:
            child.close()

    process = ctx.Process(target=prepare_child)
    process.start()
    child.close()
    try:
        ready = receive(parent)
        if ready["phase"] != "build-miss":
            raise ValueError("Expected actual cache miss")
        try:
            with coordinator.lock("prepare", timeout=0):
                raise ValueError("Second preparation acquired live lock")
        except LockTimeout:
            pass
        print("Concurrent fresh build: emergency fallback during cache miss", flush=True)
        ticks_before = cpu_ticks(process.pid)
        start = time.monotonic()
        fallback = coordinator.emergency(fixture)
        end = time.monotonic()
        ticks_after = cpu_ticks(process.pid)
        if (not process.is_alive() or fallback["generation"] != 1 or
                fallback["fallback"]["decision"]["from"] != fixture["sha256"] or
                fallback["fallback"]["decision"]["to"] != old or
                not fallback["fallback"]["decision"]["changed"]):
            raise ValueError("Concurrent fallback failed")
        built = receive(parent)
        if built["phase"] != "built" or built["checkpoints"]["invalidated"] != ready["started"]:
            raise ValueError("Unexpected build report")
        overlap = overlap_seconds(ready["started"], built["ended"], start, end)
        cpu = (ticks_after - ticks_before) / os.sysconf("SC_CLK_TCK")
        if overlap <= 0 or cpu <= 0:
            raise ValueError("No measured build overlap or CPU progress during fallback")
        public_before = evidence_tools.snapshot_files(root)
        cold_before = evidence_tools.snapshot_files(store)
        cache_before = evidence_tools.snapshot_files(workspace)
        parent.send("stale")
        if receive(parent) != {"phase": "stale-rejected"}:
            raise ValueError("Stale build commit not rejected")
        if (evidence_tools.snapshot_files(root) != public_before or
                evidence_tools.snapshot_files(store) != cold_before or
                evidence_tools.snapshot_files(workspace) != cache_before):
            raise ValueError("Stale commit modified files")
        parent.send("replan")
        committed = receive(parent)
        process.join(TIMEOUT)
        if committed["phase"] != "committed" or process.exitcode != 0:
            raise ValueError("Replanned commit failed")
    finally:
        parent.close()
        if process.is_alive():
            process.kill()
        process.join()

    audit = life.audit(config, store, source, source_config, builder=builder)
    result = committed["commit"]
    if (result["generation"] != 2 or not result["result"]["changed"] or
            audit["active"] != expected or audit["pin"] != expected or
            rb.output_snapshot(config, "module") != module or
            input_mark(source, source_config, builder) != mark or
            evidence_tools.snapshot_files(workspace) != cache_before or
            mode.hashes(store / "releases" / old) != pin["files"] or
            mode.hashes(root / "releases" / old) != pin["files"] or
            mode.hashes(root / "releases" / fixture["sha256"]) != fixture["files"]):
        raise ValueError("Concurrent fresh build final audit failed")
    life.retention.assert_no_handoff(root)
    return {"old": old, "new": expected, "surrogate": fixture["sha256"],
            "input_fingerprint": mark, "build": built["build"],
            "build_seconds": round(built["ended"] - built["started"], 3),
            "build_phases_seconds": {k: round(v - built["started"], 3)
                                     for k, v in built["checkpoints"].items()},
            "build_overlap_seconds": round(overlap, 6),
            "builder_cpu_delta_seconds": cpu, "fallback": fallback,
            "replanned_commit": result, "commit_seconds": committed["commit_seconds"],
            "cache_hit": committed["cache_hit"], "audit": audit,
            "preparation_lock_exclusive": True, "build_overlapped_fallback": True,
            "stale_commit_rejected": True, "stale_files_unchanged": True,
            "module_unchanged": True, "cache_unchanged": True, "old_preserved": True,
            "surrogate_unchanged": True, "source_inputs_unchanged": True,
            "empty_cache_at_start": True, "target_absent_at_start": True,
            "handoff_clear": True, "promotion_authorized": False}


def rehearsal(config, source, evidence, parent, *, builder=BUILDER, exercise_fn=exercise):
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical historical evidence")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    expected = live["geoip"]["geoip.dat"]
    mark = input_mark(source, config, builder)
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    prior = baseline.inspect(historical, evidence / "baseline-store")["sha256"]
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != prior]
    others = [p.name for p in (evidence / "geobase/releases").iterdir()
              if rb.DIGEST.fullmatch(p.name) and p.name not in [prior, *old]]
    if len(old) != 1 or len(others) != 1 or expected in (old[0], others[0]):
        raise ValueError("Expected historical A/B/C and distinct current live digest")
    rb.require_space(config, "before concurrent build fixture copy", [(parent, sum(
        (evidence / name).stat().st_size for name in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-concurrent-build-", dir=parent))
    for name in ("geobase", "baseline-store"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root, store = work / "geobase", work / "baseline-store"
    journal.switch(local, old[0])
    if baseline.pin_active(local, store)["sha256"] != old[0]:
        raise ValueError("Historical baseline setup failed")
    (root / "releases" / prior).rename(work / "seed-hot")
    (store / "releases" / prior).rename(work / "seed-cold")
    rb.fsync_dir(root / "releases")
    rb.fsync_dir(store / "releases")
    rb.fsync_dir(work)
    fixture = {"sha256": others[0], "files": mode.hashes(root / "releases" / others[0])}
    mode.apply(local, store, fixture, "candidate", eligible=True)
    result = exercise_fn(local, store, fixture, source, config, expected, builder=builder)
    if (evidence_tools.snapshot_files(evidence) != before or
            input_mark(source, config, builder) != mark or
            any(rb.output_snapshot(config, k) != v for k, v in live.items())):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-concurrent-fresh-build",
            "workspace": str(work), "historical_pin": prior, "current_live_digest": expected,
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
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError, EOFError) as exc:
        parser.exit(1, f"Concurrent fresh build rejected: {exc}\n")


if __name__ == "__main__":
    main()
