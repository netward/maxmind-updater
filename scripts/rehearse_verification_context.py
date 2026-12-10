#!/usr/bin/env python3
"""Compare scoped and uncached fallback on byte-identical historical fixtures."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
from geobase_release import dat_verification_scope

rb, mode, baseline = life.rb, life.mode, life.baseline


def rehearsal(config, evidence, parent):
    if evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical historical rehearsal directory")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    original = deepcopy(config)
    original["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    pin = baseline.inspect(original, evidence / "baseline-store")
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != pin["sha256"]]
    others = [p.name for p in (evidence / "geobase/releases").iterdir()
              if rb.DIGEST.fullmatch(p.name) and p.name not in [pin["sha256"], *old]]
    if len(old) != 1 or len(others) != 1:
        raise ValueError("Expected historical A/B/C")
    other = others[0]
    cases = {}
    initial = final = None
    for name, reuse in (("control", False), ("optimized", True)):
        rb.require_space(config, "before verification comparison copy", [(parent, sum(
            (evidence / key).stat().st_size for key in before) + rb.MIB)])
        work = Path(tempfile.mkdtemp(prefix="mmu-verification-", dir=parent))
        for sub in ("geobase", "baseline-store"):
            shutil.copytree(evidence / sub, work / sub)
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
        root, store = work / "geobase", work / "baseline-store"
        fixture = {"sha256": other, "files": mode.hashes(root / "releases" / other)}
        mode.apply(local, store, fixture, "candidate", eligible=True)
        start_snapshot = evidence_tools.snapshot_files(work)
        if initial is None:
            initial = start_snapshot
        elif initial != start_snapshot:
            raise ValueError("Benchmark initial files differ")
        print("Verification benchmark: " + name, flush=True)
        start = time.monotonic()
        with dat_verification_scope(reuse=reuse) as stats:
            result = life.fallback(local, store, fixture)
        seconds = round(time.monotonic() - start, 3)
        if (result["decision"]["from"] != other or result["decision"]["to"] != pin["sha256"] or
                result["decision"]["selected_mode"] != "maxmind" or not result["decision"]["changed"] or
                result["build_invoked"] or result["new_prune_invoked"] or
                baseline.inspect(local, store) != pin or not result["module_unchanged"]):
            raise ValueError("Benchmark fallback failed")
        after = evidence_tools.snapshot_files(work)
        if final is None:
            final = after
        elif final != after:
            raise ValueError("Benchmark final files differ")
        cases[name] = {"workspace": str(work), "elapsed_seconds": seconds,
                       "fallback": result, "verification": stats}
        print(f"Verification benchmark: {name} PASS ({seconds:.3f}s)", flush=True)
    control, optimized = (cases[k]["verification"] for k in ("control", "optimized"))
    if (control["hits"] != 0 or optimized["hits"] <= 0 or
            control["calls"] != optimized["calls"] or
            optimized["parses"] >= control["parses"] or
            optimized["parses"] + optimized["hits"] != optimized["calls"]):
        raise ValueError("Verification comparison invalid")
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-verification-comparison",
            "pin": pin["sha256"], "surrogate": other, "cases": cases,
            "initial_bytewise_equal": True, "final_bytewise_equal": True,
            "source_unchanged": True, "evidence_unchanged": True,
            "promotion_authorized": False, "lock_wait_included": False}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"))
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Verification comparison rejected: {exc}\n")


if __name__ == "__main__":
    main()
