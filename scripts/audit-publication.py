#!/usr/bin/env python3
"""Read-only inventory of accepted publication bytes; not a promotion gate."""
import argparse
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from build_cache import output_snapshot
from geobase_release import sha256
from release_retention import DIGEST, directory, regular, read_json, validate_manifest

LOCK = Path("/run/lock/maxmind-updater.lock")


def audit(config, private_root):
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat" or not private_root.is_absolute():
        raise ValueError("Expected absolute publication paths")
    public = output.parent
    if public.resolve() == private_root.resolve() or public.resolve() in private_root.resolve().parents or private_root.resolve() in public.resolve().parents:
        raise ValueError("Overlapping publication stores")
    channel = private_root / "publication"
    if not directory(private_root) or not directory(channel):
        raise ValueError("Unsafe private publication directories")
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(channel / "geoip.dat")
    local.setdefault("build", {}).update(write_sha256=True, write_version_json=True)
    public_geoip = output_snapshot(config, "geoip")
    public_module = output_snapshot(config, "module")
    private_geoip = output_snapshot(local, "geoip")
    pin = read_json(channel / "baseline-pin.json")
    digest = pin.get("sha256")
    if type(pin.get("schema_version")) is not int or pin["schema_version"] != 1 or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Invalid baseline pin")
    release = channel / "releases" / digest
    if not directory(release):
        raise ValueError("Unsafe pinned release directory")
    manifest = validate_manifest(release / "manifest.json", "releases", "geoip.dat", "geoip", digest)
    dat, checksum = release / "geoip.dat", release / "geoip.dat.sha256"
    if not regular(dat) or not regular(checksum) or dat.stat().st_size != manifest["size_bytes"] or sha256(dat) != digest or checksum.stat().st_size != 65 or checksum.read_bytes() != (digest + "\n").encode("ascii"):
        raise ValueError("Pinned baseline checksum or size mismatch")
    state = read_json(private_root / "cycle-state.json")
    archive = private_root / "prepared-publication.zip"
    if state.get("status") not in ("ok", "degraded") or state.get("stage") != "complete" or state.get("active_sha256") != private_geoip["geoip.dat"]:
        raise ValueError("Private cycle not complete or active digest differs")
    if not regular(archive) or sha256(archive) != state.get("archive_sha256"):
        raise ValueError("Prepared archive digest differs from cycle state")
    return {
        "schema_version": 1,
        "public_geoip_sha256": public_geoip["geoip.dat"],
        "public_module_sha256": public_module["module.txt"],
        "private_geoip_sha256": private_geoip["geoip.dat"],
        "private_baseline_sha256": digest,
        "private_baseline_matches_public": digest == public_geoip["geoip.dat"],
        "private_mode": state["mode"],
        "private_cycle_status": state["status"],
        "private_run_id": state["run_id"],
        "archive_sha256": state["archive_sha256"],
        "scope": "byte-integrity-only",
        "promotion_authorized": False,
    }


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/opt/maxmind-updater/config.yaml"))
    parser.add_argument("--private-root", type=Path, default=Path("/root/mmu-private-candidates"))
    args = parser.parse_args()
    try:
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
            result = audit(config, args.private_root)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Publication audit rejected: {exc}\n")


if __name__ == "__main__":
    main()
