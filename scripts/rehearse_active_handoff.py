#!/usr/bin/env python3
"""Active MaxMind A->C handoff with real SIGKILL, historical MaxMind data only."""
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

import active_baseline_handoff as hand
import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
from geobase_release import dat_verification_scope

rb, baseline, journal, mode, retention = hand.rb, hand.baseline, hand.journal, hand.mode, hand.retention
POINTS = ("handoff-preparing", "handoff-intent", "journal-version.json",
          "journal-latest.json", "publication-committed", "pin-staged", "pin-committed")
POST = set(POINTS[3:])


def single_point(points):
    if len(points) != 1 or points[0] not in POINTS:
        raise ValueError("Select exactly one --point per service invocation")
    return points[0]


def phase_done(point, phase, start, timings):
    seconds = round(time.monotonic() - start, 3)
    timings[phase] = seconds
    print(f"Active handoff {point}: {phase} complete ({seconds:.3f}s)", flush=True)
    return seconds


def kill_at(config, store, source_config, workspace, digest, point):
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            hand.handoff(config, store, source_config, workspace, digest, checkpoint=checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Handoff did not reach SIGKILL checkpoint")


def exercise(config, store, fixture, source_config, workspace, digest, point, *, via_fallback=False):
    if point not in POINTS:
        raise ValueError("Unknown handoff checkpoint")
    timings = {}
    start = time.monotonic()
    root = hand.root_for(config, store)
    old = baseline.inspect(config, store)
    module = rb.output_snapshot(config, "module")
    before = rb.output_snapshot(config, "geoip")
    if before["geoip.dat"] != old["sha256"] or digest in (old["sha256"], fixture["sha256"]):
        raise ValueError("Expected active baseline and distinct new digest")
    phase_done(point, "initial_validation", start, timings)
    start = time.monotonic()
    kill_at(config, store, source_config, workspace, digest, point)
    phase_done(point, "sigkill", start, timings)
    start = time.monotonic()
    if not retention.handoff_pending(root):
        raise ValueError("Handoff guard absent after crash")
    for operation in (lambda: mode.plan(config, store, fixture),
                      lambda: journal.switch(config, fixture["sha256"]),
                      lambda: journal.recover(config),
                      lambda: baseline.pin_active(config, store),
                      lambda: baseline.restore_release(config, store),
                      lambda: retention.protected_baseline(root)):
        try:
            operation()
        except ValueError as exc:
            if "Unresolved baseline handoff" not in str(exc):
                raise
        else:
            raise ValueError("Writer permitted during handoff")
    phase_done(point, "writer_guards", start, timings)
    start = time.monotonic()
    fallback = None
    with dat_verification_scope() as recovery_profile:
        if via_fallback:
            fallback = life.fallback(config, store, fixture)
            recovered = fallback["startup"]
        else:
            recovered = life.startup(config, store)
    seconds = phase_done(point, "recovery", start, timings)
    start = time.monotonic()
    expected = digest if point in POST else old["sha256"]
    action = "discard-preparing" if point == "handoff-preparing" else "roll-forward" if point in POST else "rollback"
    if (recovered["handoff"] != {"action": action, "sha256": expected} or
            recovered["pin"] != expected or recovered["journal"]["sha256"] != expected or
            rb.output_snapshot(config, "module") != module or retention.handoff_pending(root)):
        raise ValueError("Handoff recovery outcome mismatch")
    if via_fallback and (fallback["decision"]["selected_mode"] != "maxmind" or
            fallback["decision"]["from"] != expected or fallback["decision"]["to"] != expected or
            fallback["decision"]["changed"] or fallback["build_invoked"] or
            fallback["new_prune_invoked"] or not fallback["module_unchanged"]):
        raise ValueError("Fallback did not preserve the recovered baseline")
    if recovery_profile["hits"] <= 0 or recovery_profile["calls"] != recovery_profile["hits"] + recovery_profile["parses"]:
        raise ValueError("Expected scoped reuse during recovery")
    if point not in POST and rb.output_snapshot(config, "geoip") != before:
        raise ValueError("Rollback did not restore original endpoints")
    if life.startup(config, store)["handoff"] is not None:
        raise ValueError("Recovery not idempotent")
    phase_done(point, "recovery_postcheck", start, timings)
    start = time.monotonic()
    with dat_verification_scope() as retry_profile:
        retry = hand.handoff(config, store, source_config, workspace, digest)
    phase_done(point, "retry", start, timings)
    if retry_profile["hits"] <= 0 or retry_profile["calls"] != retry_profile["hits"] + retry_profile["parses"]:
        raise ValueError("Expected scoped reuse during retry")
    start = time.monotonic()
    if retry["changed"] != (point not in POST) or baseline.inspect(config, store)["sha256"] != digest:
        raise ValueError("Handoff retry mismatch")
    if (rb.output_snapshot(config, "geoip")["geoip.dat"] != digest or
            rb.output_snapshot(config, "module") != module or
            mode.hashes(root / "releases" / old["sha256"]) != old["files"] or
            mode.hashes(store / "releases" / old["sha256"]) != old["files"] or
            retention.handoff_pending(root) or hand.phases(root)):
        raise ValueError("Handoff final audit mismatch")
    phase_done(point, "final_audit", start, timings)
    return {"checkpoint": point, "signal": "SIGKILL", "recovered": expected,
            "phase_seconds": timings,
            "verification": {"recovery": recovery_profile, "retry": retry_profile},
            "recovery_via_fallback": via_fallback, "fallback": fallback,
            "action": action, "recovery_seconds": seconds, "retry_changed": retry["changed"],
            "writers_blocked": True, "old_preserved": True, "module_unchanged": True,
            "idempotent": True, "active": digest, "pin": digest, "journal_clear": True}


def rehearsal(config, evidence, parent, points, *, via_fallback=False):
    point = single_point(points)
    service_start = time.monotonic()
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical PR43 evidence")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    pin = baseline.inspect(historical, evidence / "baseline-store")
    new = pin["sha256"]
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != new]
    other = [p.name for p in (evidence / "geobase/releases").iterdir()
             if rb.DIGEST.fullmatch(p.name) and p.name not in [new, *old]]
    if len(old) != 1 or len(other) != 1:
        raise ValueError("Expected three known MaxMind releases")
    old, other = old[0], other[0]
    cache = deepcopy(config)
    cache["paths"]["output_geoip_path"] = str(evidence / "independent-cache/geobase/geoip.dat")
    state = retention.read_json(evidence / "independent-cache" / life.CACHE)
    if state["outputs"] != rb.output_snapshot(cache, "geoip") or state["outputs"]["geoip.dat"] != new:
        raise ValueError("Historical independent cache evidence mismatch")
    cases = []
    for point in points:
        setup_start = time.monotonic()
        print("Active handoff case: " + point, flush=True)
        rb.require_space(config, "before handoff copy", [(parent, sum(
            (evidence / name).stat().st_size for name in before) + rb.MIB)])
        work = Path(tempfile.mkdtemp(prefix="mmu-active-handoff-", dir=parent))
        for name in ("geobase", "baseline-store", "independent-cache"):
            shutil.copytree(evidence / name, work / name)
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
        root, store, workspace = work / "geobase", work / "baseline-store", work / "independent-cache"
        journal.switch(local, old)
        if baseline.pin_active(local, store)["sha256"] != old:
            raise ValueError("Historical pin setup failed")
        fixture = {"sha256": other, "files": mode.hashes(root / "releases" / other)}
        cache_before = evidence_tools.snapshot_files(workspace)
        setup_seconds = round(time.monotonic() - setup_start, 3)
        print(f"Active handoff {point}: fixture_setup complete ({setup_seconds:.3f}s)", flush=True)
        result = exercise(local, store, fixture, config, workspace, new, point,
                          via_fallback=via_fallback)
        result["phase_seconds"]["fixture_setup"] = setup_seconds
        if evidence_tools.snapshot_files(workspace) != cache_before:
            raise ValueError("Handoff modified independent cache")
        result.update(workspace=str(work), cache_unchanged=True)
        cases.append(result)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    elapsed = round(time.monotonic() - service_start, 3)
    print(f"Active handoff {point}: source/evidence audit PASS ({elapsed:.3f}s total)", flush=True)
    return {"schema_version": 1, "scope": "isolated-active-baseline-handoff",
            "elapsed_seconds": elapsed,
            "old": old, "new": new, "surrogate": other, "cases": cases,
            "historical_prepared_fixture": True, "source_unchanged": True,
            "evidence_unchanged": True, "promotion_authorized": False}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--point", action="append", choices=POINTS, required=True)
    parser.add_argument("--via-fallback", action="store_true",
                        help="Recover through full emergency fallback instead of startup alone")
    args = parser.parse_args()
    try:
        single_point(args.point)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"), args.point,
                                   via_fallback=args.via_fallback)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Active baseline handoff rejected: {exc}\n")


if __name__ == "__main__":
    main()
