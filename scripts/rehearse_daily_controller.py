#!/usr/bin/env python3
"""Isolated daily cache/controller integration with an unchanged baseline pin.

Only historical MaxMind surrogate fixtures. A new baseline digest is deliberately
rejected before publication; durable pin rotation is a separate stage.
"""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_publication_mode as mode
from build_cache import run_independent_geoip

rb = mode.rb
baseline = mode.baseline


def daily_cycle(config, store, fixture, source, source_config, requested="maxmind",
                *, eligible=False):
    """Refresh independent MaxMind and apply the isolated mode decision.

    Caller owns the global lock; strict denial and existing integrity checks
    precede generation. No production config, writer, or pin change.
    """
    root = mode.journal.root_for(config)
    source_root = rb.root_for(source_config).resolve()
    if (root == source_root or root.is_relative_to(source_root)
            or source_root.is_relative_to(root)):
        raise ValueError("Daily rehearsal requires a separate public copy")
    initial = mode.plan(config, store, fixture, requested, eligible=eligible)
    pin = baseline.inspect(config, store)
    public = {kind: rb.output_snapshot(config, kind) for kind in ("geoip", "module")}
    workspace = root.parent / "independent-cache"
    workspace.mkdir(mode=0o700, exist_ok=True)
    start = time.monotonic()
    built = run_independent_geoip(source, source_config, workspace)
    build_seconds = round(time.monotonic() - start, 3)
    if built["sha256"] != pin["sha256"]:
        raise ValueError("New baseline requires pin rotation; publication unchanged")
    local = deepcopy(source_config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    _, independent = rb.release(workspace / "geobase", built["sha256"], local)
    _, pinned = rb.release(store, pin["sha256"], config)
    # Identical DAT may have a separately generated publication timestamp.
    # Preserve the canonical pinned metadata and compare semantic fields.
    for field in ("sha256", "size_bytes", "groups", "tags"):
        if independent[field] != pinned[field]:
            raise ValueError("Independent baseline metadata differs from pin")
    if baseline.inspect(config, store) != pin or any(
            rb.output_snapshot(config, kind) != snapshot for kind, snapshot in public.items()):
        raise ValueError("Independent build changed pin or publication")
    result = mode.apply(config, store, fixture, requested, eligible=eligible)
    if any(result[key] != initial[key] for key in ("from", "to", "changed", "selected_mode")):
        raise ValueError("Daily mode decision changed")
    if baseline.inspect(config, store) != pin or rb.output_snapshot(config, "module") != public["module"]:
        raise ValueError("Daily postcondition failed")
    return {"build": {**built, "seconds": build_seconds}, "decision": result,
            "pin_unchanged": True, "module_unchanged": True}


def rehearsal(config, source, parent, target):
    evidence = {}

    def exercise(local, digest):
        root = mode.journal.root_for(local)
        store = root.parent / "baseline-store"
        if not evidence:
            store.mkdir(mode=0o700)
            (store / "releases").mkdir(mode=0o700)
            pin = baseline.pin_active(local, store)
            rb.release(root, digest, local)
            fixture = {"sha256": digest, "files": mode.hashes(root / "releases" / digest)}
            activation = mode.apply(local, store, fixture, "candidate", eligible=True)
            kept = daily_cycle(local, store, fixture, source, config, "auto", eligible=True)
            if (not kept["build"]["rebuilt"] or kept["decision"]["changed"]
                    or kept["decision"]["to"] != digest):
                raise ValueError("Daily refresh did not retain surrogate")
            evidence.update(pin=pin["sha256"], fixture=fixture, activation=activation,
                            retained=kept)
            return dict(activation)
        restored = daily_cycle(local, store, evidence["fixture"], source, config, "auto")
        if (restored["build"]["rebuilt"] or not restored["decision"]["changed"]
                or restored["decision"]["to"] != digest
                or restored["decision"]["fallback_reason"] != "fixture_ineligible"):
            raise ValueError("Daily fallback did not restore pinned baseline on cache hit")
        evidence["fallback"] = restored
        return dict(restored["decision"])

    report = rb.rehearse(config, parent, target, switch=exercise)
    report["scope"] = "isolated-daily-controller-same-pin"
    report["daily"] = evidence
    return report


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="known historical MaxMind SHA256")
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, source, Path("/root"), args.target)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Daily controller rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
