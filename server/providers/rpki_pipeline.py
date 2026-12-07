#!/usr/bin/env python3
"""Manually prepare private DAT with a bounded sequential Routinator session."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
import yaml

import rpki_lifecycle as rl
import rpki_snapshot as rs
import staged_publication as sp
from private_publication import LOCK


def prepare(base, root, config, mode, timeout):
    if mode == "maxmind":
        if config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot":
            rl.assert_idle()
        return sp.prepare(base, root, config, "maxmind")
    if config.get("candidate_build", {}).get("rpki_source") != "routinator_snapshot":
        raise ValueError("Sequential preparation requires rpki_source: routinator_snapshot")
    # Never attempt a fallback while a validator might still be running.
    rl.assert_idle()
    try:
        rs.capture(root, config, session=lambda stage: rl.managed_session(stage, timeout))
    except InterruptedError:
        raise
    except rs.ERRORS as exc:
        rl.assert_idle()
        if mode != "auto":
            raise
        print(f"RPKI refresh failed ({type(exc).__name__}); preparing independent MaxMind", flush=True)
        return sp.prepare(base, root, config, "maxmind")
    rl.assert_idle()
    return sp.prepare(base, root, config, mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("/opt/maxmind-updater"))
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--mode", choices=("candidate", "auto", "maxmind"), default="auto")
    parser.add_argument("--validation-timeout", type=int, default=1800)
    args = parser.parse_args()
    old = {sig: signal.signal(sig, rl.interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        if os.geteuid() != 0:
            raise ValueError("Managed preparation requires root")
        if not 60 <= args.validation_timeout <= 3600:
            raise ValueError("Validation timeout must be 60..3600 seconds")
        config = yaml.safe_load((args.base / "config.yaml").read_text())
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = prepare(args.base, args.root, config, args.mode, args.validation_timeout)
        print(json.dumps(result, indent=2))
    except (rs.ERRORS + sp.ERRORS) as exc:
        parser.exit(1, f"Sequential preparation rejected: {exc}\n")
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    main()
