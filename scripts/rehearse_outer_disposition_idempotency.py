#!/usr/bin/env python3
"""Crash twice: nested publication, then stale outer disposition archival."""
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
import rehearse_outer_nested_disposition as nested
import rehearse_safe_replan_execution as rehearsal
from split_publication_locks import SplitLocks

r, d, rb = disposition.r, disposition.d, disposition.rb
CASES = {
    "archive-preparing": "geo-rollback",
    "archive-committed": "module-rollback",
    "intent-removed": "module-forward",
}


def retry_archival(locks, receipt_sha, state_sha, proposal_sha, *args, point, **kwargs):
    """No inherited preparation lease. Verify both crash and repeat postconditions."""
    path = locks.directory / disposition.execution.INTENT
    archive = disposition.archive_path(locks, receipt_sha)
    stage = archive.with_suffix(".preparing")
    root = locks.directory.parent
    selected = (receipt_sha, state_sha, proposal_sha, *args)
    with locks.lock("prepare"):
        state = locks.capture()
        before = r.evidence_tools.snapshot_files(root)
        receipt = d.read_private(path)
        if d.digest(receipt) != receipt_sha or d.digest(r._json_bytes(state)) != state_sha:
            raise ValueError("Unexpected archival selection")
        if rb.present(archive) or rb.present(stage):
            raise ValueError("Archive already exists before first attempt")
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
                disposition.dispose(coordinator, *selected, checkpoint=checkpoint, **kwargs)
            raise AssertionError("Expected archival crash checkpoint")
        finally:
            sender.close()

    proc = ctx.Process(target=child)
    proc.start()
    sender.close()
    try:
        reached = r.concurrent.receive(reader)
        proc.join(r.concurrent.TIMEOUT)
        if reached != point or proc.exitcode != -signal.SIGKILL:
            raise ValueError("Expected actual archival SIGKILL")
    finally:
        reader.close()
        if proc.is_alive():
            proc.kill()
        proc.join()
    with locks.lock("prepare"), r.dat_verification_scope():
        if locks.capture() != state:
            raise ValueError("Archival crash changed publication")
        active_expected = point != "intent-removed"
        scratch_expected = point == "archive-preparing"
        if (rb.present(path) != active_expected or rb.present(stage) != scratch_expected
                or rb.present(archive) == scratch_expected):
            raise ValueError("Unexpected interrupted archival files")
        saved = stage if scratch_expected else archive
        raw = d.read_private(saved)
        envelope = d.decode(raw)
        if (bytes.fromhex(envelope["receipt_hex"]) != receipt
                or envelope["state"] != state or envelope["state_sha256"] != state_sha):
            raise ValueError("Interrupted archival bytes differ")
        interrupted = dict(before)
        if not active_expected:
            del interrupted[str(path.relative_to(root))]
        interrupted[str(saved.relative_to(root))] = d.digest(raw)
        if r.evidence_tools.snapshot_files(root) != interrupted:
            raise ValueError("Archival crash modified unexpected files")
        st = saved.stat()
        result = disposition.dispose(locks, *selected, **kwargs)
        final = r.evidence_tools.snapshot_files(root)
        expected = dict(before)
        del expected[str(path.relative_to(root))]
        expected[str(archive.relative_to(root))] = d.digest(raw)
        at = archive.stat()
        if (final != expected or locks.capture() != state
                or d.read_private(archive) != raw
                or result["archive_sha256"] != d.digest(raw)
                or (at.st_dev, at.st_ino, at.st_mtime_ns) != (st.st_dev, st.st_ino, st.st_mtime_ns)):
            raise ValueError("Retry rewrote archive or changed state")
        # A third call must be read-only and preserve the original inode.
        repeated = disposition.dispose(locks, *selected, **kwargs)
        end = archive.stat()
        if (repeated != result or r.evidence_tools.snapshot_files(root) != final
                or locks.capture() != state or d.read_private(archive) != raw
                or (end.st_dev, end.st_ino, end.st_mtime_ns) != (at.st_dev, at.st_ino, at.st_mtime_ns)):
            raise ValueError("Repeated archival was not idempotent")
    return result, {"crash_point": point, "sigkill_exitcode": proc.exitcode,
                    "interrupted_active": active_expected, "interrupted_scratch": scratch_expected,
                    "interrupted_archive": not scratch_expected,
                    "interrupted_sha256": d.digest(raw),
                    "archive_inode": at.st_ino, "archive_device": at.st_dev,
                    "archive_mtime_ns": at.st_mtime_ns,
                    "archive_bytes_unchanged": True, "archive_identity_unchanged": True,
                    "retry_identical": True, "repeat_read_only": True,
                    "state_unchanged": True, "elapsed_seconds": round(time.monotonic() - started, 3)}


def exercise(locks, proposal, sha, *args, case, **kwargs):
    def runner(locks, *selection, **options):
        return retry_archival(locks, *selection, point=case, **options)
    return nested.exercise(locks, proposal, sha, *args, case=CASES[case],
                           dispose_runner=runner, **kwargs)


def run(config, report_path, expected_report_sha, parent, case):
    def runner(locks, proposal, sha, *args, **kwargs):
        return exercise(locks, proposal, sha, *args, case=case, **kwargs)
    result = rehearsal.rehearsal(config, report_path, expected_report_sha, parent, runner=runner)
    result["scope"] = "isolated-outer-disposition-idempotency"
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
