#!/usr/bin/env python3
"""Read and strictly validate a MaxMind Updater immutable release manifest.

No external URLs from the manifest are used: release URLs are constructed from
the trusted GEODATA_URL and the validated SHA256. This prevents URL injection,
cross-origin requests and path traversal from a compromised JSON document.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

MAX_MANIFEST_BYTES = 64 * 1024
MAX_GEOIP_BYTES = 512 * 1024 * 1024
HEX64 = re.compile(r"[a-f0-9]{64}\Z")


class ManifestError(ValueError):
    pass


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ManifestError(f"Duplicate JSON key: {key}")
        obj[key] = value
    return obj


def parse_manifest(path: Path, kind: str = 'geoip') -> tuple[str, int]:
    if kind not in ('geoip', 'module'):
        raise ManifestError('Unsupported artifact kind')
    max_size = MAX_GEOIP_BYTES if kind == 'geoip' else 16 * 1024 * 1024
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_MANIFEST_BYTES:
        raise ManifestError("Missing, empty, or oversized latest.json")
    try:
        manifest = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ManifestError(f"Invalid JSON constant: {value}")),
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Invalid latest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ManifestError("Manifest must be an object")
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ManifestError("Unsupported manifest schema_version")
    checksum = manifest.get("sha256")
    if not isinstance(checksum, str) or HEX64.fullmatch(checksum) is None:
        raise ManifestError("Manifest sha256 must be a lowercase 64-digit hexadecimal string")
    if manifest.get("version") != checksum:
        raise ManifestError("Manifest version does not equal sha256")

    size = manifest.get("size_bytes")
    if type(size) is not int or not 0 < size <= max_size:
        raise ManifestError("Invalid manifest size_bytes")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ManifestError("Missing manifest files")
    required = {
        "geoip": f"releases/{checksum}/geoip.dat",
        "sha256": f"releases/{checksum}/geoip.dat.sha256",
    }
    if kind == "module":
        required = {
            "module": f"module-releases/{checksum}/module.txt",
            "sha256": f"module-releases/{checksum}/module.txt.sha256",
        }
    for key, relative in required.items():
        if files.get(key) != relative:
            raise ManifestError(f"Unexpected manifest files.{key} path")
    return checksum, size


def main() -> int:
    if len(sys.argv) not in (2, 3):
        print("Usage: resolve_manifest.py <latest.json> [geoip|module]", file=sys.stderr)
        return 2
    try:
        checksum, size = parse_manifest(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else 'geoip')
    except (ManifestError, OSError) as exc:
        print(f"GeoIP release manifest rejected: {exc}", file=sys.stderr)
        return 1
    print(checksum, size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
