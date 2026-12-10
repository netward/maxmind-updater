#!/usr/bin/env python3
"""SIGKILL and restart of the isolated integrated writer at durable boundaries."""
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

import rehearse_integrated_preparation as r
import integrated_writer as writer
from split_publication_locks import SplitLocks, StalePreparation

POINTS = ("before-geo", "after-geo", "after-module")


def exercise(config, store, fixture, source, source_config, expected, *,
             sources, builder=r.BUILDER, crash_point="after-geo", emergency=False):
    if crash_point not in POINTS or (emergency and crash_point != "after-geo"):
        raise ValueError("Invalid integrated crash scenario")
    root = r.life.isolated_root(config, store)
    ctx = multiprocessing.get_context("fork")
    reader, sender = ctx.Pipe(duplex=False)

    def child():
        reader.close()
        def before_pair(locks, token, geo, mod, mark, fallback):
            writer.begin(locks, token, geo, mod, mark)
            def checkpoint(name):
                if name == crash_point:
                    sender.send({"point": name, "fallback": fallback})
                    os.kill(os.getpid(), signal.SIGKILL)
            writer.resume(locks, source, source_config, sources, builder,
                          checkpoint=checkpoint)
            raise AssertionError("Expected crash checkpoint")
        try:
            r.exercise(config, store, fixture, source, source_config, expected,
                       sources=sources, builder=builder, before_pair=before_pair)
        finally:
            sender.close()

    process = ctx.Process(target=child)
    process.start()
    sender.close()
    try:
        report = r.concurrent.receive(reader)
        process.join(r.concurrent.TIMEOUT)
        if report["point"] != crash_point or process.exitcode != -signal.SIGKILL:
            raise ValueError("Expected actual SIGKILL at integrated boundary")
    finally:
        reader.close()
        if process.is_alive():
            process.kill()
        process.join()
    locks = SplitLocks(config, store)
    workspace = root.parent / "independent-cache"
    cache_before = r.evidence_tools.snapshot_files(workspace)
    staged_before = r.evidence_tools.snapshot_files(root.parent / "prepared-module")
    with locks.lock("prepare"), r.dat_verification_scope():
        record = writer.load(locks)
        token = record["token"]
        state = locks.capture()
        if writer.phase(locks, state, record) != crash_point:
            raise ValueError("Unexpected durable boundary after SIGKILL")
        mod = record["module_seal"]["sha256"]
    result = {"scenario": "integrated-writer-crash", "crash_point": crash_point,
              "sigkill_exitcode": process.exitcode, "fallback": report["fallback"],
              "generation_after_crash": state["generation"],
              "geo_after_crash": state["geoip"]["geoip.dat"],
              "module_after_crash": state["module"]["module.txt"],
              "old": token["pin"]["sha256"], "new": expected,
              "old_module": token["module"]["module.txt"], "new_module": mod,
              "module_seal": record["module_seal"]}
    if emergency:
        result["emergency"] = locks.emergency(fixture)
        with locks.lock("prepare"):
            public_before = r.evidence_tools.snapshot_files(root)
            cold_before = r.evidence_tools.snapshot_files(store)
            try:
                writer.resume(locks, source, source_config, sources, builder)
            except StalePreparation:
                pass
            else:
                raise ValueError("Emergency-invalidated cycle resumed")
            if (r.evidence_tools.snapshot_files(root) != public_before or
                    r.evidence_tools.snapshot_files(store) != cold_before or
                    writer.load(locks) != record):
                raise ValueError("Rejected cycle modified durable state")
        result.update(stale_rejected=True, intent_clear=False)
    else:
        started = time.monotonic()
        with locks.lock("prepare"), r.dat_verification_scope():
            resumed = writer.resume(locks, source, source_config, sources, builder)
            if r.rb.present(locks.directory / writer.INTENT) or r.rb.present(locks.directory / writer.STAGE):
                raise ValueError("Integrated cycle intent not cleared")
        result.update(resumed)
        result["recovery_seconds"] = round(time.monotonic() - started, 3)
    if (r.evidence_tools.snapshot_files(workspace) != cache_before or
            r.evidence_tools.snapshot_files(root.parent / "prepared-module") != staged_before):
        raise ValueError("Recovery changed prepared cache or module")
    result.update(cache_unchanged=True, sealed_module_unchanged=True,
                  promotion_authorized=False)
    return result


def rehearsal(config, source, evidence, parent, sources, *, builder=r.BUILDER,
              crash_point="after-geo", emergency=False):
    before = r.check_sources(sources)
    def run(*args, **kwargs):
        return exercise(*args, sources=sources, crash_point=crash_point,
                        emergency=emergency, **kwargs)
    result = r.concurrent.rehearsal(config, source, evidence, parent,
                                    builder=builder, exercise_fn=run)
    if r.check_sources(sources) != before:
        raise ValueError("External source evidence changed")
    result.update(scope="isolated-integrated-writer-crash", module_sources_unchanged=True)
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--module-sources", type=Path, required=True)
    parser.add_argument("--crash-point", choices=POINTS, default="after-geo")
    parser.add_argument("--emergency-after-crash", action="store_true")
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    with r.rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load((source / "config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = rehearsal(config, source, args.evidence, Path("/root"),
                               args.module_sources, crash_point=args.crash_point,
                               emergency=args.emergency_after_crash)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
