#!/usr/bin/env python3
"""Exercise private lock contention and public Emergency on historical public data.

The private fixtures are synthetic, not current provider or RPKI payloads.
"""
import argparse
from contextlib import contextmanager, redirect_stdout, ExitStack
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import sync_providers as sp
import rpki_snapshot as rs
import private_retention as pr
from private_lease import private_lease
import rehearse_module_transaction as rehearsal

crash, life, rb = rehearsal.crash, rehearsal.life, rehearsal.rb
KINDS = ("provider", "rpki", "candidate")


def provider_generation(directory, n, stamp, active=False):
    path = directory / ("generation-" + f"{n:032x}")
    path.mkdir(mode=0o700)
    files = {}
    for name in sp.FILES:
        (path / name).write_bytes(name.encode())
        files[name] = {"database_sha256": sp.checksum(path / name)}
    sp.write_json(path / "manifest.json", {"schema_version": 1,
                  "checked_at": stamp.isoformat(), "files": files})
    os.utime(path, (stamp.timestamp(), stamp.timestamp()))
    if active:
        sp.write_json(directory / "current.json", {"schema_version": 1,
            "generation": path.name, "manifest_sha256": sp.checksum(path / "manifest.json")})
    return path


def candidate(root, name, stamp):
    path = root / ("run-" + name)
    path.mkdir(mode=0o700)
    with private_lease(path, "candidate"):
        bundle = path / "candidate"
        bundle.mkdir(mode=0o700)
        for n in ("geoip-baseline.dat", "geoip-candidate.dat"):
            (bundle / n).write_bytes((name + n).encode())
        (bundle / "candidate-report.json").write_text(json.dumps({
            "schema_version": 1, "policy": "missing-maxmind-asn-dual-bgp-private",
            "baseline_sha256": pr.sha256(bundle / "geoip-baseline.dat"),
            "candidate_sha256": pr.sha256(bundle / "geoip-candidate.dat")}))
    for p in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        os.utime(p, ns=(stamp, stamp))
    os.utime(path, ns=(stamp, stamp))
    return path


@contextmanager
def killed_reader(provider, snapshot, run):
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            with sp.generation_lock(provider, shared=True), rs.lock(snapshot, shared=True), \
                    private_lease(run, "candidate", shared=True, create=False):
                os.write(write, b"1")
                while True:
                    signal.pause()
        except BaseException:
            os._exit(1)
    os.close(write)
    try:
        if not select.select([read], [], [], 10)[0] or os.read(read, 1) != b"1":
            raise ValueError("Private reader did not acquire leases")
        yield pid
    finally:
        os.close(read)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _, status = os.waitpid(pid, 0)
        if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
            raise ValueError("Private reader did not terminate by SIGKILL")


def blocked(operation):
    try:
        operation()
    except BlockingIOError:
        return True
    raise ValueError("Conflicting private writer was not blocked")


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point != "private-leases":
        raise ValueError("Invalid private lease scenario")
    root = life.isolated_root(config, store)
    locks = rehearsal.setup(config, store)
    private = root.parent / "private-lease-fixture"
    private.mkdir(mode=0o700)
    provider, snapshot = sp.store(private), rs.store(private)
    now = datetime.now(timezone.utc)
    active = provider_generation(provider, 1, now, True)
    old = provider_generation(provider, 2, now - timedelta(days=8))
    newest = provider_generation(provider, 3, now - timedelta(hours=1))
    conf = {"provider_maintenance": {"retention_enabled": True, "keep_last": 2},
            "candidate_retention": {"enabled": True, "keep_last": 1}}
    clock = time.time_ns()
    run = candidate(private, "old", clock - 100 * 3600 * 10**9)
    recent = candidate(private, "new", clock - 3600 * 10**9)
    before = crash.evidence_tools.snapshot_files(private)
    geo = rb.output_snapshot(config, "geoip")
    mod = rb.output_snapshot(config, "module")
    pin = life.baseline.inspect(config, store)
    def provider_prune():
        with sp.generation_lock(provider):
            return sp.retention(provider, conf, False, now)
    with killed_reader(provider, snapshot, run):
        with ExitStack() as stack:
            stack.enter_context(sp.generation_lock(provider, shared=True))
            stack.enter_context(rs.lock(snapshot, shared=True))
            stack.enter_context(private_lease(run, "candidate", shared=True, create=False))
        denied = {
            "provider": blocked(provider_prune),
            "rpki": blocked(lambda: rs.prune(private, conf, dry_run=False)),
            "candidate": blocked(lambda: pr.run(private, conf, False, releases=False, now_ns=clock))}
        # The child retains all three private read leases throughout Emergency.
        emergency = locks.emergency(fixture)
        if emergency["fallback"]["decision"]["changed"]:
            raise ValueError("Unexpected fallback switch")
        # Locks are the only allowed new files in the synthetic snapshot store.
        after = crash.evidence_tools.snapshot_files(private)
        if {k:v for k,v in after.items() if not k.endswith(".lock")} != {
                k:v for k,v in before.items() if not k.endswith(".lock")}:
            raise ValueError("Blocked writer changed private evidence")
    if provider_prune() != [old]:
        raise ValueError("Expected one provider generation deletion")
    with rs.lock(snapshot):
        pass
    if pr.run(private, conf, False, releases=False, now_ns=clock) != [run]:
        raise ValueError("Expected one candidate bundle deletion")
    if (old.exists() or run.exists() or not all(p.exists() for p in (active, newest, recent))
            or rb.output_snapshot(config, "geoip") != geo or rb.output_snapshot(config, "module") != mod
            or life.baseline.inspect(config, store) != pin):
        raise ValueError("Private lease final audit failed")
    return {"scenario": point, "blocked_writers": denied, "shared_readers": 3,
            "reader_signal": "SIGKILL", "locks_reacquired": 3,
            "provider_deleted": 1, "candidate_deleted": 1,
            "private_fixture_synthetic": True, "rpki_payload_deleted": False,
            "emergency": emergency, "geoip_unchanged": True, "module_unchanged": True,
            "pin_unchanged": True, "promotion_authorized": False}


def run(config, evidence, parent):
    report = crash.rehearsal(config, evidence, parent, "private-leases", exercise_fn=exercise)
    report["scope"] = "isolated-private-lease-contract"
    return report


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = run(config, args.evidence, Path("/root"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
