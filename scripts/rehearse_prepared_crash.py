#!/usr/bin/env python3
"""Real SIGKILL of prepared import in a private copy of accepted PR55 evidence."""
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

import prepared_release as prepared
import rehearse_rotation_crash as evidence_tools
from split_publication_locks import SplitLocks

life, rb, mode = prepared.life, prepared.rb, prepared.mode
baseline, journal = life.baseline, life.journal
POINTS = ("import-preparing", "import-intent", "hot-imported", "cold-imported",
          "journal-version.json", "journal-latest.json", "handoff-complete")
POST = {"journal-latest.json", "handoff-complete"}


def kill(operation, point):
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            operation(checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Prepared import did not reach " + point)


def exercise(config, store, fixture, source_config, workspace, digest, point):
    if point not in POINTS:
        raise ValueError("Invalid checkpoint")
    root = life.isolated_root(config, store)
    locks = SplitLocks(config, store)
    locks.initialize()
    old = baseline.inspect(config, store)
    module = rb.output_snapshot(config, "module")
    cache = evidence_tools.snapshot_files(workspace)
    with locks.lock("prepare"):
        token = locks.capture()
        seal = prepared.seal_release(locks, token, source_config, workspace, digest)
    def publish(checkpoint):
        child = SplitLocks(config, store)
        with child.lock("prepare"):
            child.commit(token, lambda: prepared.publish_sealed(
                child, token, seal, source_config, workspace, checkpoint=checkpoint))
    start = time.monotonic()
    kill(publish, point)
    kill_seconds = round(time.monotonic() - start, 3)
    if not prepared.pending(locks):
        raise ValueError("Prepared lease missing after kill")
    # New commits and retention must fail before touching stores.
    with locks.lock("prepare"):
        try:
            locks.capture()
        except ValueError as exc:
            if "Unresolved prepared import" not in str(exc):
                raise
        else:
            raise ValueError("Pending import allowed capture")
    retained = deepcopy(config)
    retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
    try:
        life.retention.run(retained, protect_baseline=True, transactional=True)
    except ValueError as exc:
        # Nested handoff guard can take precedence.
        if "Unresolved" not in str(exc):
            raise
    else:
        raise ValueError("Retention allowed pending import")
    # Restarted emergency process uses publication lock only.
    emergency = locks.emergency(fixture)
    selected = digest if point in POST else old["sha256"]
    action = "roll-forward" if point in POST else ("discard-preparing" if point == "import-preparing" else "rollback")
    if emergency["prepared_recovery"] != {"action": action, "sha256": selected}:
        raise ValueError("Unexpected prepared recovery")
    if emergency["generation"] != 2 or emergency["fallback"]["decision"]["to"] != selected:
        raise ValueError("Unexpected recovery fence")
    if (prepared.pending(locks) or baseline.inspect(config, store)["sha256"] != selected or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != selected or
            any(mode.hashes(p / "releases" / old["sha256"]) != old["files"] for p in (root, store))):
        raise ValueError("Prepared recovery postcondition failed")
    with locks.lock("prepare"):
        fresh = locks.capture()
        if point not in POST:
            prepared.check_seal(locks, fresh, seal)
            retry = locks.commit(fresh, lambda: prepared.publish_sealed(
                locks, fresh, seal, source_config, workspace))
            if retry["generation"] != 3 or not retry["result"]["changed"]:
                raise ValueError("Retry did not commit")
        else:
            retry = None
    with locks.lock("publication"):
        if prepared.recover(locks) is not None:
            raise ValueError("Recovery not idempotent")
    if (baseline.inspect(config, store)["sha256"] != digest or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != digest or
            rb.output_snapshot(config, "module") != module or
            evidence_tools.snapshot_files(workspace) != cache or
            any(mode.hashes(p / "releases" / digest) != seal["files"] for p in (root, store))):
        raise ValueError("Final prepared audit failed")
    life.retention.assert_no_handoff(root)
    life.retention.assert_no_deletion(root)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Journal remains")
    return {"checkpoint": point, "signal": "SIGKILL", "kill_seconds": kill_seconds,
            "old": old["sha256"], "new": digest, "recovered": selected, "action": action,
            "emergency": emergency, "retry": retry, "active": digest, "pin": digest,
            "retention_blocked": True, "writer_blocked": True, "lease_clear": True,
            "journal_clear": True, "idempotent": True, "cache_unchanged": True,
            "module_unchanged": True, "old_preserved": True, "promotion_authorized": False}


def rehearsal(config, evidence, parent, point, *, exercise_fn=exercise):
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-concurrent-build-"):
        raise ValueError("Expected accepted PR55 workspace")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    historical = deepcopy(config)
    historical["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    digest = baseline.inspect(historical, evidence / "baseline-store")["sha256"]
    if rb.output_snapshot(historical, "geoip")["geoip.dat"] != digest:
        raise ValueError("Evidence active/pin mismatch")
    olds = [p.name for p in (evidence / "baseline-store/releases").iterdir()
            if rb.DIGEST.fullmatch(p.name) and p.name != digest]
    others = [p.name for p in (evidence / "geobase/releases").iterdir()
              if rb.DIGEST.fullmatch(p.name) and p.name not in [digest, *olds]]
    if len(olds) != 1 or len(others) != 1:
        raise ValueError("Expected accepted A/B/D fixture")
    cache_cfg = life.independent_config(config, evidence / "independent-cache")
    state = life.retention.read_json(evidence / "independent-cache" / life.CACHE)
    if state["outputs"] != rb.output_snapshot(cache_cfg, "geoip") or state["outputs"]["geoip.dat"] != digest:
        raise ValueError("Historical cache bytes differ")
    rb.require_space(config, "before prepared crash fixture copy", [(parent, sum(
        (evidence / n).stat().st_size for n in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-prepared-crash-", dir=parent))
    for name in ("geobase", "baseline-store", "independent-cache"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root, store = work / "geobase", work / "baseline-store"
    journal.switch(local, olds[0])
    baseline.pin_active(local, store)
    for src, dst in ((root / "releases" / digest, work / "seed-hot"),
                     (store / "releases" / digest, work / "seed-cold")):
        prepared.move(src, dst)
    fixture = {"sha256": others[0], "files": mode.hashes(root / "releases" / others[0])}
    result = exercise_fn(local, store, fixture, config, work / "independent-cache", digest, point)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-prepared-import-crash",
            "workspace": str(work), "historical_prepared_fixture": True,
            "source_unchanged": True, "evidence_unchanged": True,
            "production_integration": False, **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--point", choices=POINTS, required=True)
    args = parser.parse_args()
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            result = rehearsal(config, args.evidence, Path("/root"), args.point)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
