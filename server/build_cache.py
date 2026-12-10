#!/usr/bin/env python3
"""Skip deterministic build work only after checking inputs and published output."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import re
import shutil
import stat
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
COMMON = ("publication_authority.py", "build_cache.py", "geobase_release.py", "maxmind_data.py", "release_retention.py", "disk_guard.py")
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


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_cached(base, config, kind, inputs, build, *, state_name=None,
               checkpoint=lambda _: None):
    from publication_authority import require
    require(Path(config["paths"]["output_geoip_path"]).parent, legacy=True)
    state_name = state_name or f"build-cache-{kind}.json"
    if state_name not in (f"build-cache-{kind}.json", "build-cache-maxmind-baseline.json"):
        raise ValueError("Invalid cache namespace")
    independent = state_name == "build-cache-maxmind-baseline.json"
    if not enabled(config):
        # Remove stale metadata before a forced/disabled build. Never let a
        # subsequent enabled run reuse a record from before this publication.
        state = base / "work" / state_name
        state.unlink(missing_ok=True)
        if independent and state.parent.is_dir():
            sync_directory(state.parent)
        checkpoint("invalidated")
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
    if independent:
        sync_directory(work)
    checkpoint("invalidated")
    build()
    hashes = output_snapshot(config, kind)
    if fingerprint(config, kind, inputs) != mark:
        raise ValueError("Build inputs changed during publication; cache not recorded")
    checkpoint("before-cache")
    _atomic_write(state, _json_bytes({"schema_version": 1,
                                     "fingerprint": mark, "outputs": hashes}))
    if independent:
        sync_directory(work)
    checkpoint("after-cache")
    return True


def run_geoip(base, config):
    def build():
        require_space(config, "before GeoIP generation", [(base / "generated/text", 0),
                                                          (base / "generated/dat", 0)])
        for name in ("generate_asn_groups.py", "build_geoip_dat.py"):
            subprocess.run([sys.executable, str(base / name)], cwd=base, check=True)
    return run_cached(base, config, "geoip", geoip_inputs(base, config), build)


def validate_independent_tree(workspace):
    """Only private, exclusively owned ordinary filesystem entries."""
    for path in workspace.rglob("*"):
        st = path.lstat()
        if (st.st_uid != os.geteuid() or
                not (stat.S_ISDIR(st.st_mode) or
                     (stat.S_ISREG(st.st_mode) and st.st_nlink == 1))):
            raise ValueError(f"Unsafe baseline workspace entry: {path}")


def clear_independent_scratch(workspace):
    """Remove only known temporary artifacts of the independent writer.

    The caller has exclusive ownership, has checked the whole tree and
    has established that no previous converter process can still write.
    Never remove a digest-named immutable directory or a committed file.
    """
    rules = (
        (workspace / "geobase/releases", r"\.release-[a-z0-9_]{8}", True),
        (workspace / "geobase", r"\.(?:geoip\.dat(?:\.bak|\.sha256)?|version\.json|latest\.json)\.[a-z0-9_]{8}", False),
        (workspace / "work", r"\.build-cache-maxmind-baseline\.json\.[a-z0-9_]{8}", False),
    )
    for parent, pattern, is_directory in rules:
        if not parent.exists():
            continue
        if not directory(parent):
            raise ValueError(f"Unsafe scratch parent: {parent}")
        for path in parent.iterdir():
            if not re.fullmatch(pattern, path.name):
                continue
            if is_directory:
                if not directory(path):
                    raise ValueError(f"Unsafe release scratch: {path}")
                shutil.rmtree(path)
            else:
                if not regular(path):
                    raise ValueError(f"Unsafe atomic scratch: {path}")
                path.unlink()
            sync_directory(parent)


def run_independent_geoip(source_base, config, workspace, *, builder=BUILDER,
                          checkpoint=lambda _: None):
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
    validate_independent_tree(workspace)
    clear_independent_scratch(workspace)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    inputs = geoip_inputs(source_base, local)
    inputs["builder"] = Path(builder)
    generated = workspace / "generated"

    def build():
        require_space(local, "before independent GeoIP generation",
                      [(generated, 0), (workspace / "geobase", 0)])
        # Intermediates are disposable and must not be mixed with a
        # previous killed generation (including .text.mmu-old).
        if generated.exists():
            if not directory(generated):
                raise ValueError("Unsafe generated directory")
            shutil.rmtree(generated)
            sync_directory(workspace)
        generate(source_base, local, generated)
        checkpoint("asn-generated")
        build_geoip(source_base, local, generated, builder,
                    strict_reuse=True, checkpoint=checkpoint)

    rebuilt = run_cached(workspace, local, "geoip", inputs, build,
                         state_name="build-cache-maxmind-baseline.json",
                         checkpoint=checkpoint)
    return {"rebuilt": rebuilt,
            "sha256": output_snapshot(local, "geoip")["geoip.dat"]}


if __name__ == "__main__":
    import yaml
    try:
        run_geoip(BASE, yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8")))
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"GeoIP build cache failed: {exc}") from exc
