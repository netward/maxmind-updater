#!/usr/bin/env python3
"""Real nested SIGKILL, Emergency and explicit stale outer archival."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import time

import outer_disposition as disposition
import safe_replan_execution as execution
import rehearse_safe_replan_execution as rehearsal
from split_publication_locks import SplitLocks, StalePreparation

r, d, rb, life = disposition.r, disposition.d, disposition.rb, disposition.life
# checkpoint, lower recovery action, new GeoIP, new Module
CASES = {
    "geo-rollback": ("geo:hot-imported", "rollback", False, False),
    "geo-forward": ("geo:publication-committed", "roll-forward", True, False),
    "module-rollback": ("module:module.txt", "rollback", True, False),
    "module-forward": ("module:module-latest.json", "roll-forward", True, True),
    "geo-preparing": ("geo:import-preparing", "discard-preparing", False, False),
    "module-preparing": ("module:intent-preparing", "discard-preparing", True, False),
    "missing-receipt": ("before-receipt-geoip", None, True, False),
}


def exercise(locks, proposal, sha, *args, case, dispose_runner=None, **kwargs):
    point, action, geo_new, mod_new = CASES[case]
    domain = "module" if point.startswith("module:") else "geo"
    prefix = ["geoip"] if domain == "module" else []
    if proposal["operations"] != ["geoip", "module"]:
        raise ValueError("Expected distinct two-operation proposal")
    root = life.isolated_root(locks.config, locks.store)
    ctx = multiprocessing.get_context("fork")
    reader, sender = ctx.Pipe(duplex=False)
    started = time.monotonic()

    def child():
        reader.close()
        coordinator = SplitLocks(locks.config, locks.store)
        def checkpoint(name):
            if name == point:
                sender.send(name)
                os.kill(os.getpid(), signal.SIGKILL)
        try:
            with coordinator.lock("prepare"):
                execution.execute(coordinator, proposal, sha, *args,
                                  checkpoint=checkpoint, **kwargs)
            raise AssertionError("Expected nested crash")
        finally:
            sender.close()

    proc = ctx.Process(target=child)
    proc.start()
    sender.close()
    try:
        reached = r.concurrent.receive(reader)
        proc.join(r.concurrent.TIMEOUT)
        if reached != point or proc.exitcode != -signal.SIGKILL:
            raise ValueError("Expected actual nested SIGKILL")
    finally:
        reader.close()
        if proc.is_alive():
            proc.kill()
        proc.join()
    with locks.lock("prepare"), locks.lock("publication"):
        interrupted = locks.read_generation()
        if interrupted != proposal["token"]["generation"] + len(prefix) + 1:
            raise ValueError("Unexpected nested generation")
        if (r.prepared.pending(locks) != (domain == "geo" and action is not None)
                or r.module.module_pending(root) != (domain == "module" and action is not None)):
            raise ValueError("Unexpected nested transaction state")
        path = locks.directory / execution.INTENT
        raw = d.read_private(path)
        outer = d.decode(raw)
        if (outer["proposal"] != proposal or outer["completed"] != prefix
                or outer["state"]["generation"] != interrupted - 1
                or rb.present(locks.directory / execution.STAGE)):
            raise ValueError("Unexpected last outer receipt")
    receipt_sha = d.digest(raw)
    others = [p for p in (root / "releases").iterdir()
              if rb.DIGEST.fullmatch(p.name)
              and p.name not in (proposal["token"]["pin"]["sha256"], proposal["target"]["geoip"])]
    if len(others) != 1:
        raise ValueError("Expected historical surrogate")
    emergency = locks.emergency({"sha256": others[0].name, "files": life.mode.hashes(others[0])})
    expected_geo = proposal["target"]["geoip"] if geo_new else proposal["token"]["pin"]["sha256"]
    expected_mod = proposal["target"]["module"] if mod_new else proposal["token"]["module"]["module.txt"]
    recovery_key = "prepared_recovery" if domain == "geo" else "module_recovery"
    other_key = "module_recovery" if domain == "geo" else "prepared_recovery"
    recovered = expected_geo if domain == "geo" else expected_mod
    if (emergency["generation"] != interrupted + 1
            or emergency[recovery_key] != ({"action": action, "sha256": recovered} if action else None)
            or emergency[other_key] is not None
            or emergency["fallback"]["decision"]["to"] != expected_geo
            or emergency["fallback"]["build_invoked"]
            or emergency["fallback"]["new_prune_invoked"]):
        raise ValueError("Unexpected nested Emergency result")
    with locks.lock("prepare"), r.dat_verification_scope():
        state = locks.capture()
        if (state["generation"] != emergency["generation"]
                or state["geoip"]["geoip.dat"] != expected_geo
                or state["module"]["module.txt"] != expected_mod
                or d.read_private(path) != raw):
            raise ValueError("Emergency endpoint or receipt changed")
        before = r.evidence_tools.snapshot_files(root.parent)
        try:
            execution.resume(locks, sha, *args, **kwargs)
        except StalePreparation:
            pass
        else:
            raise ValueError("Emergency-invalidated outer resume succeeded")
        if locks.capture() != state or r.evidence_tools.snapshot_files(root.parent) != before:
            raise ValueError("Rejected resume modified workspace")
        state_sha = d.digest(r._json_bytes(state))
    # Release the preparation lease before a fresh process is forked for
    # archival crash rehearsal. The disposition API rechecks all selection.
    retry = None
    if dispose_runner is None:
        with locks.lock("prepare"):
            result = disposition.dispose(locks, receipt_sha, state_sha, sha, *args, **kwargs)
    else:
        result, retry = dispose_runner(locks, receipt_sha, state_sha, sha, *args, **kwargs)
    with locks.lock("prepare"), r.dat_verification_scope():
        archive = Path(result["archive"])
        envelope = d.decode(d.read_private(archive))
        after = r.evidence_tools.snapshot_files(root.parent)
        # Disposition must modify exactly the selected outer intent and new archive.
        expected = dict(before)
        del expected[str(path.relative_to(root.parent))]
        expected[str(archive.relative_to(root.parent))] = result["archive_sha256"]
        if (after != expected or locks.capture() != state
                or bytes.fromhex(envelope["receipt_hex"]) != raw
                or result["endpoint_advanced"] != (action == "roll-forward" or action is None)):
            raise ValueError("Outer disposition changed unexpected data")
        execution.check_archive(locks, proposal)
        # The original disposition belongs to its earlier epoch; clearing
        # the outer intent must not grant fresh publication authority.
        try:
            execution.planner.plan(locks, *args, **kwargs)
        except StalePreparation:
            pass
        else:
            raise ValueError("Old disposition unexpectedly reauthorized")
        if r.evidence_tools.snapshot_files(root.parent) != after:
            raise ValueError("Rejected planning modified workspace")
    return {"case": case, "crash_point": point, "sigkill_exitcode": proc.exitcode,
            "generation_after_crash": interrupted, "generation": state["generation"],
            "receipt": outer, "receipt_sha256": receipt_sha, "state": state,
            "emergency": emergency, "nested_action": action, "disposition": result,
            "stale_resume_rejected": True, "old_plan_rejected": True,
            "lower_journals_clear": True, "intent_clear": True,
            "publication_unchanged": True, "rebuild_invoked": False,
            "module_render_invoked": False, "promotion_authorized": False,
            "production_integration": False,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            **({"archival_retry": retry} if retry is not None else {})}


def run(config, report_path, expected_report_sha, parent, case):
    def runner(locks, proposal, sha, *args, **kwargs):
        return exercise(locks, proposal, sha, *args, case=case, **kwargs)
    result = rehearsal.rehearsal(config, report_path, expected_report_sha, parent, runner=runner)
    result["scope"] = "isolated-outer-nested-disposition"
    return result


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
            report = run(config, args.report, args.report_sha256, Path("/root"), args.case)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
