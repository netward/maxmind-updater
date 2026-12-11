#!/usr/bin/env python3
"""Rehearse stale disposition on a new private copy of accepted nested evidence."""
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

import integrated_disposition as d
import integrated_writer as writer
import rehearse_integrated_preparation as r
from split_publication_locks import SplitLocks

POINTS = ("archive-preparing", "archive-committed", "intent-removed")


def config_for(config, work):
    return r.life.independent_config(config, work)


def exercise(config, work, expected, *, cache_origin=None, crash_point=None):
    if crash_point is not None and crash_point not in POINTS:
        raise ValueError("Invalid disposition crash point")
    local = config_for(config, work)
    root, store = work / "geobase", work / "baseline-store"
    locks = SplitLocks(local, store)
    before = r.evidence_tools.snapshot_files(root)
    cold = r.evidence_tools.snapshot_files(store)
    cache = r.evidence_tools.snapshot_files(work / "independent-cache")
    module = r.evidence_tools.snapshot_files(work / "prepared-module")
    prepared = r.evidence_tools.snapshot_files(work / "prepared-release")
    inputs = r.evidence_tools.snapshot_files(work / "prepared-inputs")
    with locks.lock("prepare"), r.dat_verification_scope():
        state = locks.capture()
        raw = d.read_private(locks.directory / writer.INTENT)
        if d.digest(raw) != expected:
            raise ValueError("Unexpected original cycle intent")
    exitcode = None
    if crash_point:
        ctx = multiprocessing.get_context("fork")
        def child():
            child_locks = SplitLocks(local, store)
            def checkpoint(name):
                if name == crash_point:
                    os.kill(os.getpid(), signal.SIGKILL)
            with child_locks.lock("prepare"):
                d.disposition(child_locks, expected, config, cache_origin=cache_origin, checkpoint=checkpoint)
            raise AssertionError("Expected disposition crash")
        proc = ctx.Process(target=child)
        proc.start()
        try:
            proc.join(r.concurrent.TIMEOUT)
            if proc.exitcode != -signal.SIGKILL:
                raise ValueError("Expected SIGKILL during disposition")
            exitcode = proc.exitcode
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
        with locks.lock("prepare"):
            path = locks.directory / writer.INTENT
            archive = d.archive_path(locks, expected)
            scratch = archive.with_suffix(".preparing")
            if tuple(r.rb.present(p) for p in (path, archive, scratch)) != {
                    "archive-preparing": (True, False, True),
                    "archive-committed": (True, True, False),
                    "intent-removed": (False, True, False)}[crash_point]:
                raise ValueError("Unexpected disposition crash boundary")
    started = time.monotonic()
    with locks.lock("prepare"), r.dat_verification_scope():
        result = d.disposition(locks, expected, config, cache_origin=cache_origin)
        repeat = d.disposition(locks, expected, config, cache_origin=cache_origin)
        if (not repeat["already_disposed"] or repeat["archive_sha256"] != result["archive_sha256"]
                or locks.capture() != state):
            raise ValueError("Disposition retry changed state")
        archive = d.decode(d.read_private(d.archive_path(locks, expected)))
        if bytes.fromhex(archive["intent_hex"]) != raw or archive["state"] != state:
            raise ValueError("Disposition archive differs from original intent")
    if any(r.evidence_tools.snapshot_files(path) != expected_files
           for path, expected_files in ((root, before), (store, cold),
               (work / "independent-cache", cache), (work / "prepared-module", module),
               (work / "prepared-release", prepared), (work / "prepared-inputs", inputs))):
        raise ValueError("Disposition modified public or prepared evidence")
    return {"scenario": "stale-intent-disposition", "crash_point": crash_point,
            "sigkill_exitcode": exitcode, "result": result, "repeat": repeat,
            "geoip": state["geoip"]["geoip.dat"], "module": state["module"]["module.txt"],
            "generation": state["generation"], "public_unchanged": True,
            "prepared_unchanged": True, "exact_intent_archived": True,
            "rebuild_invoked": False, "module_render_invoked": False,
            "promotion_authorized": False, "production_integration": False,
            "recovery_seconds": round(time.monotonic() - started, 3)}


def rehearsal(config, report_path, parent, *, crash_point=None):
    r.life.journal.file_hash(report_path)
    report = json.loads(report_path.read_bytes())
    if (report.get("scope") != "isolated-integrated-nested-crash"
            or report.get("scenario") != "integrated-nested-crash"
            or report.get("sigkill_exitcode") != -9
            or report.get("production_integration") is not False
            or report.get("promotion_authorized") is not False
            or report.get("intent_clear") is not False
            or not all(report.get(k) is True for k in (
                "lower_journals_clear", "stale_rejected", "source_unchanged",
                "evidence_unchanged", "cache_unchanged", "sealed_module_unchanged",
                "module_sources_unchanged"))):
        raise ValueError("Expected accepted PR64 stale-intent evidence")
    source = Path(report["workspace"])
    if (source.parent != parent or source.resolve() != source
            or not source.name.startswith("mmu-concurrent-build-")):
        raise ValueError("Expected canonical isolated PR64 workspace")
    r.life.journal.private_dir(source)
    before = r.evidence_tools.snapshot_files(source)
    raw = d.read_private(source / "coordination" / writer.INTENT)
    record = d.decode(raw)
    if (record["module_seal"] != report["module_seal"]
            or record["geo_seal"]["digest"] != report["new"]
            or record["token"]["pin"]["sha256"] != report["old"]
            or record["token"]["module"]["module.txt"] != report["old_module"]):
        raise ValueError("Intent differs from accepted evidence")
    r.rb.require_space(config, "before stale disposition fixture copy",
                       [(parent, sum((source / n).stat().st_size for n in before) + r.rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-stale-disposition-", dir=parent))
    shutil.copytree(source, work, dirs_exist_ok=True, symlinks=True)
    if r.evidence_tools.snapshot_files(work) != before:
        raise ValueError("Disposition fixture copy differs")
    result = exercise(config, work, d.digest(raw), cache_origin=source / "independent-cache",
                      crash_point=crash_point)
    if (result["generation"] != report["generation"]
            or result["geoip"] != report["geo_after_recovery"]
            or result["module"] != report["module_after_recovery"]
            or r.evidence_tools.snapshot_files(source) != before):
        raise ValueError("Disposition changed original fixture or endpoint")
    return {"schema_version": 1, "scope": "isolated-stale-intent-disposition",
            "source_workspace": str(source), "workspace": str(work),
            "source_unchanged": True, "source_report_sha256": d.digest(report_path.read_bytes()),
            **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--crash-point", choices=POINTS)
    args = parser.parse_args()
    base = Path("/opt/maxmind-updater")
    with r.rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load((base / "config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = rehearsal(config, args.report, Path("/root"), crash_point=args.crash_point)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
