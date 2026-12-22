#!/usr/bin/env python3
"""Offline rollback rehearsal on a NEW private copy; never switches the live store."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

if Path(__file__).resolve().parent.name == "scripts":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from build_cache import output_snapshot
from disk_guard import require_space, MIB
from geobase_release import _atomic_copy, _atomic_write, _json_bytes, sha256, validate_build
from release_retention import DIGEST, directory, regular, present, validate_manifest

LOCK = Path("/run/lock/maxmind-updater.lock")
GEO_FILES = {"geoip.dat", "geoip.dat.sha256", "manifest.json", "report.json"}
MODULE_FILES = {"module.txt", "module.txt.sha256", "manifest.json"}
FLAT_GEO = ("geoip.dat", "geoip.dat.sha256", "version.json", "latest.json")
FLAT_MODULE = ("module.txt", "module.txt.sha256", "module-latest.json")


def root_for(config):
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat" or not directory(output.parent):
        raise ValueError("Unsafe publication root")
    for flag in ("write_sha256", "write_version_json"):
        if config.get("build", {}).get(flag, True) is not True:
            raise ValueError("Rehearsal requires both legacy metadata files")
    return output.parent


def release(root, digest, config):
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Expected complete lowercase SHA256")
    store = root / "releases"
    path = store / digest
    if not directory(store) or not directory(path):
        raise ValueError("Unsafe immutable release directory")
    if {p.name for p in path.iterdir()} != GEO_FILES or not all(regular(path / n) for n in GEO_FILES):
        raise ValueError("Unsafe immutable release contents")
    manifest = validate_manifest(path / "manifest.json", "releases", "geoip.dat", "geoip", digest)
    dat, checksum = path / "geoip.dat", path / "geoip.dat.sha256"
    if dat.stat().st_size != manifest["size_bytes"] or sha256(dat) != digest or checksum.stat().st_size != 65 or checksum.read_bytes() != (digest + "\n").encode("ascii"):
        raise ValueError("Immutable release checksum or size mismatch")
    validation = validate_build(dat, config, path / "report.json", None)
    if sorted(validation["dat_groups"]) != manifest.get("tags") or validation["counts"] != manifest.get("groups"):
        raise ValueError("Immutable release metadata does not match DAT/report")
    return path, manifest


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def switch_isolated(config, digest):
    """Switch an isolated fixture only. Caught failures restore flat endpoints.

    Caller owns the private test directory. No durable intent/recovery yet:
    abrupt death can leave a partial flat switch and a staging directory.
    """
    root = root_for(config)
    from publication_authority import require
    require(root, legacy=True)
    before = output_snapshot(config, "geoip")
    previous = before["geoip.dat"]
    target, manifest = release(root, digest, config)
    if digest == previous:
        return {"from": previous, "to": digest, "changed": False}
    changes = [
        ("geoip.dat.bak", root / "geoip.dat"),
        ("geoip.dat", target / "geoip.dat"),
        ("geoip.dat.sha256", target / "geoip.dat.sha256"),
        ("version.json", _json_bytes({"file": "geoip.dat", "sha256": digest,
                                     "updated_at": manifest["published_at"]})),
        ("latest.json", target / "manifest.json"),
    ]
    for name, _ in changes:
        dest = root / name
        if present(dest) and not regular(dest):
            raise ValueError("Unsafe switch destination: " + name)
    budget = sum(len(src) if isinstance(src, bytes) else src.stat().st_size for _, src in changes)
    budget += sum((root / name).stat().st_size for name, _ in changes if present(root / name))
    require_space(config, "before isolated switch", [(root, budget + MIB)])
    stage = Path(tempfile.mkdtemp(prefix=".switch-", dir=root))
    committed = []
    cleanup = False
    try:
        for index, (name, source) in enumerate(changes):
            new, old = stage / f"new-{index}", stage / f"old-{index}"
            if isinstance(source, bytes):
                _atomic_write(new, source)
            else:
                _atomic_copy(source, new)
            if present(root / name):
                _atomic_copy(root / name, old)
        fsync_dir(stage)
        for index, (name, _) in enumerate(changes):
            os.replace(stage / f"new-{index}", root / name)
            committed.append((index, name))
            fsync_dir(root)
        after = output_snapshot(config, "geoip")
        if after["geoip.dat"] != digest or sha256(root / "geoip.dat.bak") != previous:
            raise ValueError("Post-switch verification failed")
        cleanup = True
    except BaseException:
        try:
            for index, name in reversed(committed):
                old = stage / f"old-{index}"
                if old.exists():
                    os.replace(old, root / name)
                else:
                    (root / name).unlink()
                fsync_dir(root)
            if output_snapshot(config, "geoip") != before:
                raise ValueError("Restored publication does not match original")
            cleanup = True
        except BaseException as recovery_error:
            raise RuntimeError(f"Recovery incomplete; retained isolated stage {stage}") from recovery_error
        raise
    finally:
        if cleanup:
            shutil.rmtree(stage)
            fsync_dir(root)
    return {"from": previous, "to": digest, "changed": True}


def copy_release(src, dst, names):
    from publication_authority import guard_store_path
    guard_store_path(dst)
    if not directory(src) or {p.name for p in src.iterdir()} != names or not all(regular(src / n) for n in names):
        raise ValueError("Unsafe release copy")
    dst.mkdir(parents=True)
    for name in sorted(names):
        _atomic_copy(src / name, dst / name)


def rehearse(config, parent, digest, switch=switch_isolated):
    source = root_for(config)
    public = output_snapshot(config, "geoip")
    module = output_snapshot(config, "module")
    active = public["geoip.dat"]
    if digest == active:
        raise ValueError("Rehearsal needs a distinct retained release")
    selected, _ = release(source, digest, config)
    current, _ = release(source, active, config)
    target_hashes = {n: sha256(selected / n) for n in GEO_FILES}
    module_digest = module["module.txt"]
    msrc = source / "module-releases" / module_digest
    if not directory(parent) or parent.resolve() == source.resolve() or source.resolve() in parent.resolve().parents:
        raise ValueError("Unsafe rehearsal parent")
    require_space(config, "before isolated copy", [(parent,
        sum((p / n).stat().st_size for p in (current, selected) for n in GEO_FILES)
        + sum((source / n).stat().st_size for n in FLAT_GEO + FLAT_MODULE)
        + sum((msrc / n).stat().st_size for n in MODULE_FILES) + MIB)])
    workspace = Path(tempfile.mkdtemp(prefix="mmu-public-rollback-", dir=parent))
    root = workspace / "geobase"
    root.mkdir(mode=0o700)
    try:
        for name in FLAT_GEO + FLAT_MODULE:
            _atomic_copy(source / name, root / name)
        for path in (current, selected):
            copy_release(path, root / "releases" / path.name, GEO_FILES)
        copy_release(msrc, root / "module-releases" / module_digest, MODULE_FILES)
        local = deepcopy(config)
        local["paths"]["output_geoip_path"] = str(root / "geoip.dat")
        if output_snapshot(local, "geoip") != public or output_snapshot(local, "module") != module:
            raise ValueError("Initial copy differs from live publication")
        start = time.monotonic()
        backward = switch(local, digest)
        backward["elapsed_seconds"] = round(time.monotonic() - start, 3)
        if output_snapshot(local, "module") != module:
            raise ValueError("Module changed during rollback")
        start = time.monotonic()
        forward = switch(local, active)
        forward["elapsed_seconds"] = round(time.monotonic() - start, 3)
        if output_snapshot(local, "geoip") != public or output_snapshot(local, "module") != module:
            raise ValueError("Round trip differs from original publication")
        if (output_snapshot(config, "geoip") != public or output_snapshot(config, "module") != module
                or {n: sha256(selected / n) for n in GEO_FILES} != target_hashes):
            raise ValueError("Source publication changed during rehearsal")
        return {"schema_version": 1, "scope": "isolated-copy-only",
                "workspace": str(workspace), "rollback": backward, "restore": forward,
                "live_geoip_sha256": active, "live_module_sha256": module_digest,
                "module_unchanged": True, "source_unchanged": True,
                "promotion_authorized": False}
    except BaseException:
        print(f"Rehearsal failed; isolated workspace retained: {workspace}", file=sys.stderr)
        raise


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="distinct existing public immutable release SHA256")
    args = parser.parse_args()
    try:
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearse(config, Path("/root"), args.target)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Isolated rollback rejected: {exc}\n")


if __name__ == "__main__":
    main()
