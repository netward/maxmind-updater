#!/usr/bin/env python3
"""Real offline independent cache rehearsal on a copied public channel."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_public_rollback as rb
import rehearse_public_crash as journal
from build_cache import run_independent_geoip


def rehearsal(config, source, parent, target):
    evidence = {}
    def exercise(local, digest):
        root = rb.root_for(local)
        workspace = root.parent / "independent-cache"
        result = journal.switch(local, digest)
        before = {kind: rb.output_snapshot(local, kind) for kind in ("geoip", "module")}
        start = time.monotonic()
        if not evidence:
            workspace.mkdir(mode=0o700)
            first = run_independent_geoip(source, config, workspace)
            if first["rebuilt"] is not True:
                raise ValueError("Fresh cache did not build")
            evidence["first"] = {**first, "seconds": round(time.monotonic() - start, 3)}
        else:
            hit = run_independent_geoip(source, config, workspace)
            if hit["rebuilt"] or hit["sha256"] != evidence["first"]["sha256"]:
                raise ValueError("Public selection change invalidated independent cache")
            evidence["hit"] = {**hit, "seconds": round(time.monotonic() - start, 3)}
        if any(rb.output_snapshot(local, kind) != snapshot for kind, snapshot in before.items()):
            raise ValueError("Independent cache modified isolated public selection")
        return result

    report = rb.rehearse(config, parent, target, switch=exercise)
    report["scope"] = "isolated-independent-maxmind-cache"
    report["cache"] = evidence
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
        parser.exit(1, f"Independent cache rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
