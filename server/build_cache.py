#!/usr/bin/env python3
"""Skip deterministic build work only after checking inputs and published output."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from geobase_release import _atomic_write, _json_bytes, sha256
from maxmind_data import country_source, datasets
from disk_guard import require_space
from release_retention import validate_manifest, read_json, directory, regular

BASE = Path("/opt/maxmind-updater")
CODE = Path(__file__).resolve().parent
BUILDER = Path("/usr/local/bin/geoip")
COMMON = ("build_cache.py", "geobase_release.py", "maxmind_data.py", "release_retention.py", "disk_guard.py")
CODE_FILES = {
    "geoip": COMMON + ("build_geoip_dat.py", "build_inputs.py", "generate_asn_groups.py"),
    "module": COMMON + ("generate_module.py",),
}


def csv_inputs(base, config):
    return {f"csv/{subdir}/{name}": base / "current" / subdir / name
            for _, _, _, names, subdir in datasets(config) for name in names}


def geoip_inputs(base, config):
    inputs = csv_inputs(base, config)
    inputs["builder"] = BUILDER
    if country_source(config) == "builtin":
        path = Path(config.get("build", {}).get("builtin_geoip_path",
                                               str(base / "base/geoip-base.dat")))
        inputs["builtin"] = path if path.is_absolute() else base / path
    return inputs


def enabled(config):
    settings = config.get("build_cache", {})
    if not isinstance(settings, dict) or type(settings.get("enabled", True)) is not bool:
        raise ValueError("build_cache.enabled must be a YAML boolean")
    force = os.environ.get("MMU_FORCE_REBUILD", "0")
    if force not in ("0", "1"):
        raise ValueError("MMU_FORCE_REBUILD must be 0 or 1")
    return settings.get("enabled", True) and force != "1"


def fingerprint(config, kind, inputs):
    # Preserve configuration order: converter output may depend on group order.
    # Do not store configuration values, credentials or temporary file paths.
    config_bytes = json.dumps(config, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode("utf-8")
    hashes = {}
    for name, path in sorted(inputs.items()):
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"Missing or empty build input: {name}")
        hashes[name] = sha256(path)
    sources = {name: sha256(CODE / name) for name in CODE_FILES[kind]}
    value = {"schema": 1, "kind": kind, "python": sys.version,
             "config": hashlib.sha256(config_bytes).hexdigest(),
             "inputs": hashes, "code": sources}
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def output_snapshot(config, kind):
    """Hash the active immutable release and required flat compatibility files."""
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    root = output.parent
    if kind == "geoip":
        store, latest, filename, key = "releases", "latest.json", "geoip.dat", "geoip"
    else:
        store, latest, filename, key = "module-releases", "module-latest.json", "module.txt", "module"
    if not directory(root) or not directory(root / store):
        raise ValueError("Unsafe publication directories")
    manifest = validate_manifest(root / latest, store, filename, key)
    digest = manifest["sha256"]
    release = root / store / digest
    if not directory(release):
        raise ValueError("Unsafe immutable release directory")
    if validate_manifest(release / "manifest.json", store, filename, key, digest) != manifest:
        raise ValueError("Immutable and latest manifest mismatch")
    checksums = [release / (filename + ".sha256")]
    paths = [root / latest, release / "manifest.json", release / filename,
             root / filename]
    if kind == "geoip":
        paths.append(release / "report.json")
    if kind == "module" or config.get("build", {}).get("write_sha256", True):
        checksums.append(root / (filename + ".sha256"))
    if kind == "geoip" and config.get("build", {}).get("write_version_json", True):
        version = root / "version.json"
        if read_json(version) != {"file": filename, "sha256": digest,
                                  "updated_at": manifest["published_at"]}:
            raise ValueError("Flat version.json mismatch")
        paths.append(version)
    for path in checksums:
        if (not regular(path) or path.stat().st_size != 65 or
                path.read_bytes() != (digest + "\n").encode("ascii")):
            raise ValueError("Published checksum mismatch")
    hashes = {}
    for path in paths + checksums:
        if not regular(path):
            raise ValueError(f"Unsafe published file: {path}")
        hashes[str(path.relative_to(root))] = sha256(path)
    for path in (release / filename, root / filename):
        if (path.stat().st_size != manifest["size_bytes"] or
                hashes[str(path.relative_to(root))] != digest):
            raise ValueError(f"Published payload mismatch: {path}")
    return hashes


def run_cached(base, config, kind, inputs, build, *, state_name=None):
    state_name = state_name or f"build-cache-{kind}.json"
    if state_name not in (f"build-cache-{kind}.json", "build-cache-maxmind-baseline.json"):
        raise ValueError("Invalid cache namespace")
    if not enabled(config):
        # Remove stale metadata before a forced/disabled build. Never let a
        # subsequent enabled run reuse a record from before this publication.
        state = base / "work" / state_name
        state.unlink(missing_ok=True)
        print(f"Build cache {kind}: disabled or forced; rebuilding", flush=True)
        build()
        return True
    mark = fingerprint(config, kind, inputs)
    work = base / "work"
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
    state = work / state_name
    try:
        record = read_json(state)
        if (record.get("schema_version") == 1 and record.get("fingerprint") == mark and
                record.get("outputs") == output_snapshot(config, kind)):
            print(f"Build cache {kind}: inputs and published files unchanged; skipping build", flush=True)
            return False
    except (OSError, ValueError, KeyError, TypeError):
        pass
    print(f"Build cache {kind}: miss; rebuilding", flush=True)
    # Do not retain an old success record through a failed build.
    state.unlink(missing_ok=True)
    build()
    hashes = output_snapshot(config, kind)
    if fingerprint(config, kind, inputs) != mark:
        raise ValueError("Build inputs changed during publication; cache not recorded")
    _atomic_write(state, _json_bytes({"schema_version": 1,
                                     "fingerprint": mark, "outputs": hashes}))
    return True


def run_geoip(base, config):
    def build():
        require_space(config, "before GeoIP generation", [(base / "generated/text", 0),
                                                          (base / "generated/dat", 0)])
        for name in ("generate_asn_groups.py", "build_geoip_dat.py"):
            subprocess.run([sys.executable, str(base / name)], cwd=base, check=True)
    return run_cached(base, config, "geoip", geoip_inputs(base, config), build)


def run_independent_geoip(source_base, config, workspace, *, builder=BUILDER):
    """Checkout-only independent MaxMind build/cache; caller holds global lock.

    Never selects the active public release or seeds from an arbitrary public
    DAT. A private workspace owns generation, output and cache metadata.
    """
    from generate_asn_groups import generate
    from build_geoip_dat import build_geoip

    workspace = Path(workspace)
    source_base = Path(source_base).resolve()
    public = Path(config["paths"]["output_geoip_path"]).resolve().parent
    if (not workspace.is_absolute() or workspace.resolve() != workspace or
            not directory(workspace) or workspace.stat().st_uid != os.geteuid() or
            workspace.stat().st_mode & 0o077):
        raise ValueError("Expected private canonical baseline workspace")
    for forbidden in (source_base, public, Path("/opt/maxmind-updater"),
                      Path("/var/www"), Path("/usr/share/nginx")):
        if workspace == forbidden or workspace in forbidden.parents or forbidden in workspace.parents:
            raise ValueError("Baseline workspace overlaps source or publication")
    if country_source(config) != "maxmind":
        raise ValueError("Independent baseline requires MaxMind Country CSV")
    # Reject redirected work/output paths, including descendants. The workspace
    # is trusted and exclusively held; no concurrent uncoordinated writers.
    for path in workspace.rglob("*"):
        if path.is_symlink() or not (directory(path) or regular(path)):
            raise ValueError(f"Unsafe baseline workspace entry: {path}")
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    inputs = geoip_inputs(source_base, local)
    inputs["builder"] = Path(builder)
    generated = workspace / "generated"

    def build():
        require_space(local, "before independent GeoIP generation",
                      [(generated, 0), (workspace / "geobase", 0)])
        generate(source_base, local, generated)
        build_geoip(source_base, local, generated, builder)

    rebuilt = run_cached(workspace, local, "geoip", inputs, build,
                         state_name="build-cache-maxmind-baseline.json")
    return {"rebuilt": rebuilt,
            "sha256": output_snapshot(local, "geoip")["geoip.dat"]}


if __name__ == "__main__":
    import yaml
    try:
        run_geoip(BASE, yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8")))
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"GeoIP build cache failed: {exc}") from exc
