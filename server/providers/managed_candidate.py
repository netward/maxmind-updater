#!/usr/bin/env python3
"""Opt-in private candidate build using the server updater's existing lock."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import tempfile
import yaml
from build_candidate import run
from fetch_providers import private_dir
from sync_providers import active_evidence, settings as sync_settings


def settings(config):
    value = config.get("candidate_build", {})
    if not isinstance(value, dict) or set(value) - {"enabled", "allow_unverified_bgp"}:
        raise ValueError("Invalid candidate_build options")
    for key in ("enabled", "allow_unverified_bgp"):
        if type(value.get(key, False)) is not bool:
            raise ValueError(f"candidate_build.{key} must be boolean")
    return value.get("enabled", False), value.get("allow_unverified_bgp", False)


def execute(base, root, config):
    enabled, allow = settings(config)
    if not enabled:
        print("Private candidate build disabled", flush=True)
        return
    root = private_dir(root)
    policy = json.loads(Path(__file__).with_name("organization-policy.json").read_text())
    # Only aliases relevant to explicitly configured groups are applied.
    policy["rules"] = [r for r in policy["rules"] if r["group"] in config["groups"]]
    evidence = active_evidence(root) if sync_settings(config)[0] else root / "evidence"
    output = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    try:
        run(base, evidence / "ipinfo.sqlite3", config, policy, evidence, output,
            Path("/usr/local/bin/geoip"), allow)
    except Exception:
        import shutil
        shutil.rmtree(output)
        raise
    print(f"Private candidate bundle: {output / 'candidate'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("/opt/maxmind-updater"))
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--lock-held", action="store_true")
    args = parser.parse_args()
    lock = Path("/run/lock/maxmind-updater.lock")
    config = yaml.safe_load((args.base / "config.yaml").read_text())
    if not settings(config)[0]:
        print("Private candidate build disabled")
        return
    if args.lock_held:
        st, inherited = lock.stat(), os.fstat(9)
        if (st.st_dev, st.st_ino) != (inherited.st_dev, inherited.st_ino):
            raise ValueError("Invalid inherited updater lock")
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args.base, args.root, config)
    else:
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            execute(args.base, args.root, config)


if __name__ == "__main__":
    main()
