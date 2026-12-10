#!/usr/bin/env python3
"""Opt-in private candidate build using the server updater's existing lock."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import tempfile
import yaml
from build_candidate import run, snapshot_hashes
from import_evidence import checksum
from contextlib import nullcontext, contextmanager
import hashlib
import re
import sys
import shutil
from fetch_providers import private_dir
from sync_providers import leased_evidence, maintenance_settings, settings as sync_settings, FILES, regular, read_json, write_json, fsync_dir
from rpki_guard import load_vrps, refresh_local
from routinator_health import settings as health_settings


def settings(config):
    value = config.get("candidate_build", {})
    if not isinstance(value, dict) or set(value) - {"enabled", "allow_unverified_bgp", "rpki_mode", "rpki_max_age_hours", "rpki_source"}:
        raise ValueError("Invalid candidate_build options")
    for key in ("enabled", "allow_unverified_bgp"):
        if type(value.get(key, False)) is not bool:
            raise ValueError(f"candidate_build.{key} must be boolean")
    if value.get("rpki_mode", "off") not in ("off", "reject_invalid", "require_valid"):
        raise ValueError("Invalid candidate_build.rpki_mode")
    if value.get("rpki_source", "file") not in ("file", "routinator_http", "routinator_snapshot"):
        raise ValueError("Invalid candidate_build.rpki_source")
    age = value.get("rpki_max_age_hours", 24)
    if type(age) is not int or not 1 <= age <= 48:
        raise ValueError("Invalid candidate_build.rpki_max_age_hours")
    return value.get("enabled", False), value.get("allow_unverified_bgp", False)


def fingerprint(base, config, policy, evidence, builder, vrps):
    source = Path(__file__).resolve().parent
    inputs = {"maxmind": snapshot_hashes(base),
              "evidence": {name: checksum(regular(evidence / name)) for name in FILES},
              "code": {str(p.relative_to(source.parent)): checksum(p)
                       for p in sorted(list(source.glob("*.py")) +
                                       list(source.parent.glob("*.py")))},
              "builder": checksum(builder), "python": sys.version,
              "config": json.dumps(config, sort_keys=False), "policy": policy,
              "vrps": vrps.digest if vrps else None}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def bundle_hashes(bundle):
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("Unsafe candidate bundle")
    return {name: checksum(regular(bundle / name)) for name in
            ("geoip-baseline.dat", "geoip-candidate.dat", "candidate-report.json")}


def cached_bundle(root, key):
    try:
        state = read_json(root / "candidate-cache.json")
        name = state.get("run")
        if (state.get("schema_version") != 1 or state.get("key") != key
                or not isinstance(name, str) or not re.fullmatch(r"run-[a-zA-Z0-9_]+", name)):
            return None
        parent = root / name
        if parent.is_symlink() or not parent.is_dir():
            return None
        bundle = parent / "candidate"
        if bundle_hashes(bundle) == state["files"]:
            return bundle
    except (ValueError, KeyError, TypeError, OSError):
        pass
    return None


def save_cache(root, key, bundle):
    with tempfile.TemporaryDirectory(prefix=".cache-", dir=root) as temp:
        state = Path(temp) / "cache.json"
        write_json(state, {"schema_version": 1, "key": key,
                           "run": bundle.parent.name, "files": bundle_hashes(bundle)})
        os.replace(state, root / "candidate-cache.json")
        fsync_dir(root)


def execute_with_evidence(base, root, config, policy, evidence, allow):
    builder = Path("/usr/local/bin/geoip")
    options = config.get("candidate_build", {})
    mode = options.get("rpki_mode", "off")
    vrps = None
    if mode != "off":
        age = options.get("rpki_max_age_hours", 24)
        health = health_settings(config)
        if options.get("rpki_source", "file") == "routinator_snapshot":
            # Imported lazily to avoid private_publication / snapshot import cycle.
            from rpki_snapshot import leased_snapshot
            with leased_snapshot(root, config) as (_, _, vrps, _):
                return build_with_vrps(base, root, config, policy, evidence, allow, builder, vrps, mode)
        if options.get("rpki_source", "file") == "routinator_http":
            vrps = refresh_local(root, age, health=health if health["enabled"] else None)
        else:
            if health["enabled"]:
                raise ValueError("Routinator health gate requires rpki_source: routinator_http")
            vrps = load_vrps(root / "vrps.json", age)
    return build_with_vrps(base, root, config, policy, evidence, allow, builder, vrps, mode)


def build_with_vrps(base, root, config, policy, evidence, allow, builder, vrps, mode):
    cache = maintenance_settings(config)["candidate_cache"]
    key = fingerprint(base, config, policy, evidence, builder, vrps) if cache else None
    if cache:
        bundle = cached_bundle(root, key)
        if bundle is not None:
            print(f"Private candidate unchanged; skipping rebuild: {bundle}", flush=True)
            return bundle
    output = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    try:
        run(base, evidence / "ipinfo.sqlite3", config, policy, evidence, output,
            builder, allow, vrps=vrps, rpki_mode=mode)
        if cache:
            if fingerprint(base, config, policy, evidence, builder, vrps) != key:
                raise ValueError("Candidate inputs changed during build")
            save_cache(root, key, output / "candidate")
    except Exception:
        shutil.rmtree(output)
        raise
    print(f"Private candidate bundle: {output / 'candidate'}", flush=True)
    return output / "candidate"


@contextmanager
def prepared_candidate(base, root, config):
    enabled, allow = settings(config)
    if not enabled:
        print("Private candidate build disabled", flush=True)
        yield None
        return
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Unsafe candidate root")
    root = root.resolve()
    for forbidden in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if root == forbidden or forbidden in root.parents:
            raise ValueError("Use a separate private candidate root")
    root = private_dir(root)
    policy = json.loads(Path(__file__).with_name("organization-policy.json").read_text())
    # Only aliases relevant to explicitly configured groups are applied.
    policy["rules"] = [r for r in policy["rules"] if r["group"] in config["groups"]]
    lease = leased_evidence(root, config) if sync_settings(config)[0] else nullcontext(root / "evidence")
    with lease as evidence:
        bundle = execute_with_evidence(base, root, config, policy, evidence, allow)
        from private_lease import private_lease
        from private_retention import candidate_record
        with private_lease(bundle.parent, "candidate", shared=True, create=False):
            candidate_record(bundle.parent)
            yield bundle
        from private_retention import maintain
        maintain(root, config, releases=False, current=bundle.parent)


def execute(base, root, config):
    with prepared_candidate(base, root, config) as bundle:
        return bundle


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
