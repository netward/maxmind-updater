#!/usr/bin/env python3
"""Check available disk space and reserve anticipated staging writes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import tempfile

MIB = 1024 * 1024
BASE = Path("/opt/maxmind-updater")


class DiskSpaceError(ValueError):
    """The configured free-space reserve cannot be maintained."""


def settings(config):
    if not isinstance(config, dict):
        raise ValueError("Invalid configuration")
    cfg = config.get("disk_guard", {})
    if not isinstance(cfg, dict) or type(cfg.get("enabled", True)) is not bool:
        raise ValueError("disk_guard.enabled must be a YAML boolean")
    mb = cfg.get("min_free_mb", 1024)
    percent = cfg.get("min_free_percent", 5)
    if type(mb) is not int or mb < 0:
        raise ValueError("disk_guard.min_free_mb must be a nonnegative integer")
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("disk_guard.min_free_percent must be an integer from 0 to 100")
    return cfg.get("enabled", True), mb * MIB, percent


def existing_parent(path):
    path = Path(path).absolute()
    while not path.exists():
        if path.is_symlink():
            raise ValueError(f"Dangling filesystem path: {path}")
        if path == path.parent:
            raise ValueError(f"No existing parent for {path}")
        path = path.parent
    return path


def existing_size(path):
    return path.stat().st_size if path.is_file() else 0


def filesystem(path):
    parent = existing_parent(path)
    info = os.statvfs(parent)
    block = info.f_frsize or info.f_bsize
    if block <= 0 or info.f_blocks <= 0:
        raise ValueError(f"Cannot determine filesystem capacity for {parent}")
    return (parent.stat().st_dev, parent, info.f_blocks * block,
            max(0, info.f_bavail) * block)


def require_space(config, phase, requests):
    active, minimum, percent = settings(config)
    if not active:
        return
    by_device = {}
    for path, extra in requests:
        if type(extra) is not int or extra < 0:
            raise ValueError("Invalid anticipated write size")
        dev, parent, total, available = filesystem(path)
        if dev not in by_device:
            by_device[dev] = [str(parent), total, available, 0]
        record = by_device[dev]
        # Conservative if free space changes between observations.
        record[1] = max(record[1], total)
        record[2] = min(record[2], available)
        record[3] += extra
    for path, total, available, extra in by_device.values():
        reserve = max(minimum, (total * percent + 99) // 100)
        required = reserve + extra
        if available < required:
            raise DiskSpaceError(
                f"Disk guard {phase}: insufficient available space at {path}; "
                f"available={available / MIB:.1f} MiB, required={required / MIB:.1f} MiB "
                f"(reserve={reserve / MIB:.1f}, anticipated writes={extra / MIB:.1f} MiB)")
        print(f"Disk guard {phase}: {path}: available={available / MIB:.1f} MiB, "
              f"required={required / MIB:.1f} MiB", flush=True)


def preflight(base, config):
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    requests = [(base / name, 0) for name in
                ("downloads", "work", "current", "generated/text", "generated/dat")]
    requests += [(output.parent, 0), (output.parent / "releases", 0)]
    if config.get("module", {}).get("enabled", False):
        requests += [(output.parent / "module-releases", 0),
                     (Path(tempfile.gettempdir()), 0)]
    require_space(config, "preflight", requests)


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=BASE / "config.yaml")
    parser.add_argument("--base", type=Path, default=BASE)
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        preflight(args.base, config)
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"Disk guard rejected: {exc}") from exc


if __name__ == "__main__":
    main()
