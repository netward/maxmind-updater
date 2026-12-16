#!/usr/bin/env python3
"""Archive one-fence stale receipts and abandoned execution scratch, isolated."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
from pathlib import Path
import sys
import time

import outer_disposition as outer
import outer_scratch_disposition as scratch_disposition
import rehearse_outer_execution_recovery as boundary
import rehearse_safe_replan_execution as rehearsal
from split_publication_locks import StalePreparation

e, r, d, rb = outer.execution, outer.r, outer.d, outer.rb
CASES = ("missing-receipt", "emergency", "admission-scratch", "torn-receipt")


def exercise(locks, proposal, sha, *args, case, **kwargs):
    if case not in CASES:
        raise ValueError("Unsupported boundary disposition scenario")
    started = time.monotonic()
    crash = boundary.exercise(locks, proposal, sha, *args, case=case, **kwargs)
    if not crash["rejected"] or crash["intent_clear"] or crash["sigkill_exitcode"] != -9:
        raise ValueError("Expected rejected outer recovery")
    root = locks.directory.parent
    active = locks.directory / e.INTENT
    stage = locks.directory / e.STAGE
    with locks.lock("prepare"), r.dat_verification_scope():
        state = locks.capture()
        before = r.evidence_tools.snapshot_files(root)
        state_sha = d.digest(r._json_bytes(state))
        a = d.read_private(active) if rb.present(active) else None
        s = d.read_private(stage) if rb.present(stage) else None
        a_sha = d.digest(a) if a is not None else None
        s_sha = d.digest(s) if s is not None else None
        if state != crash["final_state"]:
            raise ValueError("Boundary state changed")
        if s is not None:
            selection = (s_sha, a_sha, state_sha, sha, *args)
            dispose = scratch_disposition.dispose
            options = kwargs
        else:
            selection = (a_sha, state_sha, sha, *args)
            dispose = outer.dispose
            options = {**kwargs, "fence_gap": 1}
        result = dispose(locks, *selection, **options)
        archive = Path(result["archive"])
        raw = d.read_private(archive)
        envelope = d.decode(raw)
        if s is not None:
            if (bytes.fromhex(envelope["scratch_hex"]) != s
                    or (bytes.fromhex(envelope["active_hex"]) if envelope["active_hex"] is not None else None) != a):
                raise ValueError("Scratch archive changed selected bytes")
        elif bytes.fromhex(envelope["receipt_hex"]) != a:
            raise ValueError("Boundary archive changed selected bytes")
        expected = dict(before)
        for path, data in ((active, a), (stage, s)):
            if data is not None:
                del expected[str(path.relative_to(root))]
        expected[str(archive.relative_to(root))] = d.digest(raw)
        if (result["archive_sha256"] != d.digest(raw)
                or locks.capture() != state or r.evidence_tools.snapshot_files(root) != expected):
            raise ValueError("Boundary disposition changed unexpected data")
        st = archive.stat()
        repeated = dispose(locks, *selection, **options)
        after = archive.stat()
        if (repeated != result or locks.capture() != state
                or r.evidence_tools.snapshot_files(root) != expected
                or (after.st_dev, after.st_ino, after.st_mtime_ns) != (st.st_dev, st.st_ino, st.st_mtime_ns)):
            raise ValueError("Boundary archival retry modified evidence")
        if case == "admission-scratch":
            # No admission or generation change ever occurred. Replanning
            # may still yield the original non-authorizing proposal.
            if e.planner.plan(locks, *args, **kwargs) != proposal:
                raise ValueError("Abandoned admission changed the valid plan")
            old_plan_rejected = False
        else:
            try:
                e.planner.plan(locks, *args, **kwargs)
            except StalePreparation:
                old_plan_rejected = True
            else:
                raise ValueError("Stale original proposal reauthorized")
        if r.evidence_tools.snapshot_files(root) != expected:
            raise ValueError("Post-disposition planning changed workspace")
    return {"case": case, "crash": crash, "generation": state["generation"],
            "state": state, "disposition": result, "archive_envelope": envelope,
            "active_receipt": d.decode(a) if a is not None else None,
            "execution_scratch": d.decode(s) if s is not None else None,
            "active_sha256": a_sha, "scratch_sha256": s_sha,
            "old_plan_rejected": old_plan_rejected, "retry_read_only": True,
            "archive_inode": st.st_ino, "archive_device": st.st_dev,
            "archive_mtime_ns": st.st_mtime_ns, "intent_clear": True,
            "publication_unchanged": True, "rebuild_invoked": False,
            "module_render_invoked": False, "promotion_authorized": False,
            "production_integration": False,
            "elapsed_seconds": round(time.monotonic() - started, 3)}


def run(config, report_path, expected_report_sha, parent, case):
    def runner(locks, proposal, sha, *args, **kwargs):
        return exercise(locks, proposal, sha, *args, case=case, **kwargs)
    result = rehearsal.rehearsal(config, report_path, expected_report_sha, parent, runner=runner)
    result["scope"] = "isolated-outer-boundary-disposition"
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
