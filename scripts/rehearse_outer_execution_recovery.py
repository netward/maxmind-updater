#!/usr/bin/env python3
"""Real SIGKILL at isolated Safe Replan outer receipt boundaries."""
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

import rehearse_safe_replan_execution as rehearsal
import safe_replan_execution as execution
import integrated_disposition as d
from split_publication_locks import SplitLocks, StalePreparation

r, rb, life = rehearsal.r, rehearsal.rb, rehearsal.life
# Checkpoint, durable completed prefix, expected rejection, emergency.
CASES = {
    "intent": ("intent-committed", [], False, False),
    "geo-receipt": ("receipt-geoip-committed", ["geoip"], False, False),
    "module-receipt": ("receipt-module-committed", ["geoip", "module"], False, False),
    "module-only": ("receipt-module-committed", ["module"], False, False),
    "missing-receipt": ("before-receipt-geoip", [], True, False),
    "torn-receipt": ("receipt-geoip-preparing", [], True, False),
    "emergency": ("after-geoip", ["geoip"], True, True),
    "admission-scratch": ("intent-preparing", [], True, False),
}


def exercise(locks, proposal, sha, *args, case, **kwargs):
    point, prefix, rejected, emergency_requested = CASES[case]
    expected_ops = ["module"] if case == "module-only" else ["geoip", "module"]
    if proposal["operations"] != expected_ops:
        raise ValueError("Unexpected proposal operations for crash scenario")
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
            raise AssertionError("Expected crash checkpoint")
        finally:
            sender.close()

    proc = ctx.Process(target=child)
    proc.start()
    sender.close()
    try:
        reached = r.concurrent.receive(reader)
        proc.join(r.concurrent.TIMEOUT)
        if reached != point or proc.exitcode != -signal.SIGKILL:
            raise ValueError("Expected actual SIGKILL at selected outer boundary")
    finally:
        reader.close()
        if proc.is_alive():
            proc.kill()
        proc.join()
    with locks.lock("prepare"):
        interrupted = locks.capture()
        path = locks.directory / execution.INTENT
        stage = locks.directory / execution.STAGE
        raw = d.read_private(stage if case == "admission-scratch" else path)
        outer = d.decode(raw)
        if outer["proposal"] != proposal or outer["completed"] != prefix:
            raise ValueError("Unexpected durable receipt")
        expected_generation = proposal["token"]["generation"] + len(prefix)
        if case in ("missing-receipt", "torn-receipt"):
            expected_generation += 1
        if interrupted["generation"] != expected_generation:
            raise ValueError("Unexpected crash generation")
    emergency = None
    if emergency_requested:
        others = [p for p in (root / "releases").iterdir()
                  if rb.DIGEST.fullmatch(p.name)
                  and p.name not in (proposal["token"]["pin"]["sha256"], proposal["target"]["geoip"])]
        if len(others) != 1:
            raise ValueError("Expected historical surrogate")
        emergency = locks.emergency({"sha256": others[0].name, "files": life.mode.hashes(others[0])})
        if (emergency["generation"] != interrupted["generation"] + 1
                or emergency["fallback"]["decision"]["changed"]
                or emergency["fallback"]["build_invoked"]
                or emergency["fallback"]["new_prune_invoked"]
                or emergency["module_recovery"] is not None
                or emergency["prepared_recovery"] is not None):
            raise ValueError("Unexpected boundary Emergency")
    with locks.lock("prepare"), r.dat_verification_scope():
        before = locks.capture()
        if emergency_requested and any(before[k] != interrupted[k] for k in ("pin", "geoip", "module")):
            raise ValueError("Boundary Emergency changed endpoints")
        if rejected:
            snapshot = r.evidence_tools.snapshot_files(root.parent)
            try:
                execution.resume(locks, sha, *args, **kwargs)
            except ValueError as exc:
                reason = str(exc)
                if case in ("missing-receipt", "emergency") and not isinstance(exc, StalePreparation):
                    raise
                if case in ("torn-receipt", "admission-scratch") and "Unresolved" not in reason:
                    raise
            else:
                raise ValueError("Unsafe outer intent resumed")
            if locks.capture() != before or r.evidence_tools.snapshot_files(root.parent) != snapshot:
                raise ValueError("Rejected resume changed workspace")
            result = {"generation": before["generation"], "final_state": before,
                      "operations": prefix, "committed_this_call": [],
                      "intent_clear": False, "rejected": True, "reason": reason}
        else:
            result = execution.resume(locks, sha, *args, **kwargs)
            if (result["resumed_prefix"] != prefix
                    or result["committed_this_call"] != expected_ops[len(prefix):]
                    or result["generation"] != proposal["expected_generation"]
                    or result["operations"] != expected_ops
                    or result["final_state"] != locks.capture()
                    or rb.present(path) or rb.present(stage)):
                raise ValueError("Unexpected resumed execution")
            result.update(rejected=False)
        execution.check_archive(locks, proposal)
    return {**result, "case": case, "crash_point": point, "sigkill_exitcode": proc.exitcode,
            "receipt_sha256": d.digest(raw), "receipt": outer, "interrupted_state": interrupted,
            "state_before_resume": before, "emergency": emergency,
            "rebuild_invoked": False, "module_render_invoked": False,
            "promotion_authorized": False, "production_integration": False,
            "archive_unchanged": True, "elapsed_seconds": round(time.monotonic() - started, 3)}


def run(config, report_path, expected_report_sha, parent, case):
    def runner(locks, proposal, sha, *args, **kwargs):
        return exercise(locks, proposal, sha, *args, case=case, **kwargs)
    result = rehearsal.rehearsal(config, report_path, expected_report_sha, parent, runner=runner)
    result["scope"] = "isolated-outer-execution-boundary-recovery"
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
