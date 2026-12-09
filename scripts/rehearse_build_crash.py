#!/usr/bin/env python3
"""Real offline independent cache SIGKILL/retry; no public writer."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
import traceback

import rehearse_rotation_crash as rotation
from build_cache import (run_independent_geoip, output_snapshot, fingerprint,
                         geoip_inputs, enabled)
from release_retention import read_json

rb, baseline, journal = rotation.rb, rotation.baseline, rotation.journal
POINTS = ("invalidated", "asn-generated", "converter-finished", "immutable-staged",
          "flat-dat", "before-cache", "after-cache")
STATE = "work/build-cache-maxmind-baseline.json"


def kill_at(build, point):
    if point not in POINTS:
        raise ValueError("Unknown checkpoint")
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            build(checkpoint=checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Independent builder did not reach requested checkpoint")


def exercise(build, workspace, local, expected, point):
    if not enabled(local):
        raise ValueError("Crash acceptance requires enabled cache")
    # Fresh fixture or intentionally invalidated fingerprint; the child must
    # actually reach a rebuild checkpoint rather than returning an old hit.
    kill_at(build, point)
    state = workspace / STATE
    committed = point == "after-cache"
    if state.exists() != committed:
        raise ValueError("Unexpected success record after SIGKILL")
    if committed and read_json(state)["outputs"] != output_snapshot(local, "geoip"):
        raise ValueError("Committed cache does not match output")
    start = time.monotonic()
    retry = build()
    retry_seconds = round(time.monotonic() - start, 3)
    if retry["rebuilt"] != (not committed) or retry["sha256"] != expected:
        raise ValueError("Unexpected independent retry")
    start = time.monotonic()
    hit = build()
    hit_seconds = round(time.monotonic() - start, 3)
    if hit != {"rebuilt": False, "sha256": expected}:
        raise ValueError("Recovered cache did not hit")
    if read_json(state)["outputs"] != output_snapshot(local, "geoip"):
        raise ValueError("Recovered cache record does not match output")
    if any(p.name.startswith((".release-", ".asn-text-", ".text.mmu-old"))
           for p in workspace.rglob("*")):
        raise ValueError("Known interrupted staging remains")
    return {"checkpoint": point, "signal": "SIGKILL",
            "record_after_kill": committed, "retry_rebuilt": retry["rebuilt"],
            "retry_seconds": retry_seconds, "hit_seconds": hit_seconds,
            "sha256": expected, "verified_cache": True, "scratch_cleared": True}


def rehearsal(config, source, evidence, parent, points):
    evidence = Path(evidence)
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical prior rehearsal directory")
    before = rotation.snapshot_files(evidence)
    evidence_config = deepcopy(config)
    evidence_config["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    pin = baseline.inspect(evidence_config, evidence / "baseline-store")
    prior = deepcopy(config)
    prior["paths"]["output_geoip_path"] = str(evidence / "independent-cache/geobase/geoip.dat")
    prior_cache = read_json(evidence / "independent-cache" / STATE)
    if (prior_cache["outputs"] != output_snapshot(prior, "geoip") or
            prior_cache["outputs"]["geoip.dat"] != pin["sha256"]):
        raise ValueError("Prior cache and pin disagree")
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    expected = public["geoip"]["geoip.dat"]
    mark = fingerprint(config, "geoip", geoip_inputs(source, config))
    cases = []
    for point in points:
        print("Build crash case: " + point, flush=True)
        workspace = Path(tempfile.mkdtemp(prefix="mmu-build-crash-", dir=parent))
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")

        def build(**kwargs):
            return run_independent_geoip(source, config, workspace, **kwargs)

        result = exercise(build, workspace, local, expected, point)
        result["workspace"] = str(workspace)
        cases.append(result)
    if (rotation.snapshot_files(evidence) != before or
            any(rb.output_snapshot(config, k) != v for k, v in public.items()) or
            fingerprint(config, "geoip", geoip_inputs(source, config)) != mark):
        raise ValueError("Source, inputs or prior evidence changed")
    return {"schema_version": 1, "scope": "isolated-independent-build-crash",
            "sha256": expected, "cases": cases, "source_unchanged": True,
            "evidence_unchanged": True, "pin_unchanged": True,
            "module_unchanged": True, "promotion_authorized": False}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--point", choices=POINTS, action="append", required=True)
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, source, args.evidence, Path("/root"), args.point)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Independent build crash rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
