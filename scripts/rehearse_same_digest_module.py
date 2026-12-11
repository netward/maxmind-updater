#!/usr/bin/env python3
"""Same-digest cycle and actual SIGKILL/Emergency on private fixture copies."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

import safe_replan as planner
import safe_replan_execution as execution
import integrated_disposition as d
import integrated_writer as writer
import rehearse_integrated_preparation as r
from split_publication_locks import SplitLocks, StalePreparation

rb, life = r.rb, r.life
CASES = {"normal": (None, False), "kill-before-geo": ("before-geo", False),
         "kill-after-geo": ("after-geo", False),
         "kill-after-noop": ("module-noop-verified", False),
         "emergency-before-geo": ("before-geo", True),
         "emergency-after-geo": ("after-geo", True)}


def module_files(root):
    return {k: v for k, v in r.evidence_tools.snapshot_files(root).items()
            if k.startswith("module-") or k.startswith("module.txt")}


def exercise(locks, args, kwargs, case):
    """Start from disposed old-old, explicitly align module once in the clone.

    The setup commit is separate from the measured same-digest cycle.
    No source file, old archive or cache metadata is rewritten.
    """
    point, emergency_requested = CASES[case]
    intent_sha, archive_sha, source, config, sources = args
    builder = kwargs["builder"]
    origin = kwargs.get("cache_origin")
    root = life.isolated_root(locks.config, locks.store)
    work = root.parent
    with locks.lock("prepare"), r.dat_verification_scope():
        proposal = planner.plan(locks, *args, **kwargs)
        if proposal["endpoint"] != "old-old":
            raise ValueError("Same-digest setup requires accepted old-old disposition")
        _, old_archive, _, record = planner.selected_archive(locks, intent_sha, archive_sha)
        geo, mod = record["geo_seal"], record["module_seal"]
        content = r.verify_module(locks, work / "prepared-inputs", config, sources, mod)
        setup = locks.commit(proposal["token"], lambda: r.module.publish(locks, content))
        token = locks.capture()
        if (setup["result"]["changed"] is not True
                or token["generation"] != proposal["token"]["generation"] + 1
                or token["pin"] != proposal["token"]["pin"]
                or token["geoip"] != proposal["token"]["geoip"]
                or token["module"]["module.txt"] != mod["sha256"]):
            raise ValueError("Same-digest setup did not align module")
        new_record = writer.begin(locks, token, geo, mod, record["geoip_fingerprint"])
        original = d.read_private(locks.directory / writer.INTENT)
        if d.decode(original) != new_record:
            raise ValueError("Unexpected cycle intent")
    snapshots = {name: r.evidence_tools.snapshot_files(work / name)
                 for name in ("independent-cache", "prepared-inputs", "prepared-module")}
    public_module = module_files(root)
    def resume(coordinator, checkpoint=lambda _: None):
        return writer.resume(coordinator, source, config, sources, builder,
                             cache_origin=origin, checkpoint=checkpoint)
    started = time.monotonic()
    exitcode = None
    interrupted = None
    emergency = None
    disposed = None
    replan = None
    if point:
        ctx = multiprocessing.get_context("fork")
        def child():
            child_locks = SplitLocks(locks.config, locks.store)
            def stop(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            with child_locks.lock("prepare"):
                resume(child_locks, stop)
            raise AssertionError("Expected same-digest SIGKILL")
        proc = ctx.Process(target=child)
        proc.start()
        try:
            proc.join(r.concurrent.TIMEOUT)
            if proc.exitcode != -signal.SIGKILL:
                raise ValueError("Expected real SIGKILL")
            exitcode = proc.exitcode
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
        with locks.lock("prepare"):
            interrupted = locks.capture()
            expected_phase = "before-geo" if point == "before-geo" else "after-geo"
            if (writer.phase(locks, interrupted, writer.load(locks)) != expected_phase
                    or interrupted["module"] != token["module"]
                    or d.read_private(locks.directory / writer.INTENT) != original):
                raise ValueError("Unexpected same-digest crash boundary")
    if emergency_requested:
        # The historical surrogate is distinct from both selected GeoIP
        # endpoints. It is not activated or promoted.
        others = [p for p in (root / "releases").iterdir()
                  if rb.DIGEST.fullmatch(p.name)
                  and p.name not in (token["pin"]["sha256"], geo["digest"])]
        if len(others) != 1:
            raise ValueError("Expected one historical surrogate")
        fixture = {"sha256": others[0].name, "files": life.mode.hashes(others[0])}
        emergency = locks.emergency(fixture)
        with locks.lock("prepare"), r.dat_verification_scope():
            state = locks.capture()
            if (state["generation"] != interrupted["generation"] + 1
                    or state["pin"] != interrupted["pin"]
                    or state["geoip"] != interrupted["geoip"]
                    or state["module"] != interrupted["module"]
                    or emergency["fallback"]["build_invoked"]
                    or emergency["fallback"]["new_prune_invoked"]
                    or emergency["fallback"]["decision"]["changed"]):
                raise ValueError("Unexpected same-digest Emergency state")
            try:
                resume(locks)
            except StalePreparation:
                pass
            else:
                raise ValueError("Emergency-invalidated same-digest cycle resumed")
            if locks.capture() != state or d.read_private(locks.directory / writer.INTENT) != original:
                raise ValueError("Stale resume changed state")
            new_sha = d.digest(original)
            disposed = d.disposition(locks, new_sha, config, cache_origin=origin)
            expected_endpoint = "old-same" if point == "before-geo" else "new-same"
            if disposed["endpoint"] != expected_endpoint:
                raise ValueError("Same-digest disposition endpoint mismatch")
            new_args = (new_sha, disposed["archive_sha256"], source, config, sources)
            fresh = planner.plan(locks, *new_args, **kwargs)
            expected_ops = ["geoip"] if point == "before-geo" else []
            if fresh["operations"] != expected_ops:
                raise ValueError("Unexpected same-digest replan operations")
            replan = execution.execute(locks, fresh, d.digest(r._json_bytes(fresh)),
                                       *new_args, **kwargs)
            final = locks.capture()
            resumed = None
    else:
        with locks.lock("prepare"), r.dat_verification_scope():
            resumed = resume(locks)
            if resumed["module_noop"] is not True:
                raise ValueError("Expected same-digest no-op")
            final = locks.capture()
    expected_gen = token["generation"] + (2 if emergency_requested else 1)
    if (final["generation"] != expected_gen or final["pin"]["sha256"] != geo["digest"]
            or final["geoip"]["geoip.dat"] != geo["digest"] or final["module"] != token["module"]
            or module_files(root) != public_module
            or rb.present(locks.directory / writer.INTENT)
            or rb.present(locks.directory / writer.STAGE)
            or rb.present(locks.directory / execution.INTENT)
            or rb.present(locks.directory / execution.STAGE)
            or d.read_private(d.archive_path(locks, intent_sha)) != old_archive
            or any(r.evidence_tools.snapshot_files(work / k) != v for k,v in snapshots.items())):
        raise ValueError("Same-digest final invariants failed")
    return {"case": case, "crash_point": point, "sigkill_exitcode": exitcode,
            "setup_generation": token["generation"], "initial_generation": proposal["token"]["generation"],
            "generation": final["generation"], "initial_token": token, "final_state": final,
            "target": proposal["target"], "original_archive_sha256": archive_sha,
            "cycle_intent_sha256": d.digest(original), "interrupted_state": interrupted,
            "emergency": emergency, "disposition": disposed, "replan": replan, "resume": resumed,
            "module_unchanged": True, "module_commit_skipped": True, "cache_inputs_unchanged": True,
            "original_archive_unchanged": True, "intent_clear": True,
            "stale_rejected": emergency_requested, "rebuild_invoked": False,
            "module_render_invoked": False, "promotion_authorized": False,
            "production_integration": False, "elapsed_seconds": round(time.monotonic()-started, 3)}


def rehearsal(config, report_path, expected_report_sha, parent, case):
    raw = Path(report_path).read_bytes()
    life.journal.file_hash(Path(report_path))
    if d.digest(raw) != expected_report_sha:
        raise ValueError("PR66 report SHA256 mismatch")
    report = json.loads(raw)
    accepted = report["proposal"]
    if (report.get("scope") != "isolated-safe-replan-planning"
            or report.get("input_scope") != "frozen-pr65-inputs"
            or report.get("current_upstream_verified") is not False
            or accepted["endpoint"] != "old-old"
            or d.digest(r._json_bytes(accepted)) != report["proposal_sha256"]
            or not all(report.get(k) is True for k in (
                "repeat_identical", "workspace_unchanged", "source_unchanged", "origin_unchanged"))
            or not all(report.get(k) is False for k in (
                "publication_invoked", "rebuild_invoked", "module_render_invoked", "production_integration"))):
        raise ValueError("Expected accepted old-old planning report")
    source = Path(report["workspace"])
    prior = Path(report["source_workspace"])
    origin = Path(accepted["inputs"]["cache_origin"]).parent
    for p, prefix in ((source, "mmu-stale-disposition-replan-"),
                      (prior, "mmu-stale-disposition-"), (origin, "mmu-concurrent-build-")):
        if p.parent != parent or p.resolve() != p or not p.name.startswith(prefix):
            raise ValueError("Unsafe fixture path")
        life.journal.private_dir(p)
    if len({source, prior, origin}) != 3 or accepted["workspace"] != str(source):
        raise ValueError("Unexpected source identity")
    snap = prior / "prepared-inputs"
    if (accepted["inputs"]["source"] != str(snap)
            or accepted["inputs"]["module_sources"] != str(snap / "module-sources")
            or accepted["inputs"]["builder"] != str(snap / "converter")):
        raise ValueError("Unexpected frozen input paths")
    originals = {p: r.evidence_tools.snapshot_files(p) for p in (source, prior, origin)}
    before = originals[source]
    rb.require_space(config, "before same-digest fixture copy",
                     [(parent, sum((source / n).stat().st_size for n in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-stale-disposition-same-module-", dir=parent))
    shutil.copytree(source, work, dirs_exist_ok=True, symlinks=True)
    if r.evidence_tools.snapshot_files(work) != before:
        raise ValueError("Same-digest clone differs")
    locks = SplitLocks(life.independent_config(config, work), work / "baseline-store")
    args = (accepted["intent_sha256"], accepted["archive_sha256"], snap, config, snap / "module-sources")
    kwargs = {"builder": snap / "converter", "cache_origin": origin / "independent-cache"}
    with locks.lock("prepare"):
        if planner.plan(locks, *args, **kwargs) != {**accepted, "workspace": str(work)}:
            raise ValueError("Clone proposal differs")
    result = exercise(locks, args, kwargs, case)
    if (any(r.evidence_tools.snapshot_files(p) != v for p,v in originals.items())
            or Path(report_path).read_bytes() != raw):
        raise ValueError("Same-digest rehearsal changed source evidence")
    return {"schema_version": 1, "scope": "isolated-same-digest-module",
            "source_report_sha256": expected_report_sha, "source_workspace": str(source),
            "workspace": str(work), "source_unchanged": True, "input_scope": "frozen-pr65-inputs",
            "current_upstream_verified": False, **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    args = parser.parse_args()
    base = Path("/opt/maxmind-updater")
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load((base / "config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = rehearsal(config, args.report, args.report_sha256, Path("/root"), args.case)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
