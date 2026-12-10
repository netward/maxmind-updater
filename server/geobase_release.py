#!/usr/bin/env python3
"""Validate and publish immutable GeoIP releases without extra Python packages.

The two legacy flat URLs remain available for existing clients. Their pair
cannot be read atomically over independent HTTP requests. New clients should
use latest.json and an immutable /releases/<sha256>/ URL.
"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
import time
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from datetime import datetime, timezone

from disk_guard import require_space, existing_size, MIB


class ReleaseError(ValueError):
    """A generated DAT or release is not safe to publish."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            raise ReleaseError("Truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
    raise ReleaseError("Protobuf varint too long")


def _fields(data: bytes):
    """Minimal protobuf wire reader for v2ray GeoIPList, GeoIP and CIDR."""
    offset = 0
    while offset < len(data):
        key, offset = _varint(data, offset)
        number, wire = key >> 3, key & 7
        if not number:
            raise ReleaseError("Invalid protobuf field number 0")
        if wire == 2:
            length, offset = _varint(data, offset)
            if length > len(data) - offset:
                raise ReleaseError("Truncated protobuf length-delimited field")
            value = data[offset:offset + length]
            offset += length
        elif wire == 0:
            value, offset = _varint(data, offset)
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            if len(data) - offset < size:
                raise ReleaseError("Truncated protobuf fixed-size field")
            value = data[offset:offset + size]
            offset += size
        else:
            raise ReleaseError(f"Unsupported protobuf wire type {wire}")
        yield number, wire, value


def _validate_cidr(message: bytes) -> None:
    address = None
    prefix = None
    for field, wire, value in _fields(message):
        if field == 1 and wire == 2:
            address = value
        elif field == 2 and wire == 0:
            prefix = value
    if address is None or prefix is None or len(address) not in (4, 16):
        raise ReleaseError("Malformed CIDR in GeoIP DAT")
    if prefix > len(address) * 8:
        raise ReleaseError("Invalid CIDR prefix in GeoIP DAT")
    # Every 4- or 16-byte sequence is a valid packed IPv4/IPv6 address.
    # Length and prefix checks above are sufficient; allocating an IP
    # object per CIDR adds no validation of the protobuf payload.


# Opt-in only: no persistent trust records, no path/mtime cache. A nested
# isolated operation shares the outer scope; a fork never inherits trust.
_DAT_SCOPE = ContextVar("mmu_dat_scope", default=None)
_DAT_CACHE_LIMIT = 8


@contextmanager
def dat_verification_scope(*, reuse=True):
    """Reuse only parsed DAT bytes within one synchronous operation.

    Each call rereads and hashes the actual bytes it would parse. All
    manifest/report/configuration/regression checks remain uncached.
    No uncoordinated concurrent writers are supported, as before.
    """
    outer = _DAT_SCOPE.get()
    pid = os.getpid()
    if outer is not None and outer[0] == pid:
        yield outer[3]
        return
    stats = {"reuse": reuse, "calls": 0, "parses": 0, "hits": 0,
             "bytes_read": 0, "read_hash_seconds": 0.0, "parse_seconds": 0.0}
    token = _DAT_SCOPE.set((pid, reuse, {}, stats))
    try:
        yield stats
    finally:
        _DAT_SCOPE.reset(token)


def inspect_dat(path: Path) -> dict[str, int]:
    """Return GeoIP tags and CIDR counts, optionally reuse byte-identical parse."""
    scope = _DAT_SCOPE.get()
    if scope is None or scope[0] != os.getpid():
        return _inspect_dat_bytes(path.read_bytes())
    _, reuse, cache, stats = scope
    start = time.perf_counter()
    data = path.read_bytes()
    key = hashlib.sha256(data).digest()
    stats["calls"] += 1
    stats["bytes_read"] += len(data)
    stats["read_hash_seconds"] += time.perf_counter() - start
    if reuse and key in cache:
        stats["hits"] += 1
        return dict(cache[key])
    stats["parses"] += 1
    start = time.perf_counter()
    try:
        groups = _inspect_dat_bytes(data)
    finally:
        stats["parse_seconds"] += time.perf_counter() - start
    if reuse:
        if len(cache) >= _DAT_CACHE_LIMIT:
            cache.pop(next(iter(cache)))
        cache[key] = tuple(groups.items())
    return groups


def _inspect_dat_bytes(data: bytes) -> dict[str, int]:
    if not data:
        raise ReleaseError("Empty geoip.dat")
    groups = {}
    for field, wire, entry in _fields(data):
        if field != 1 or wire != 2:
            continue
        code = None
        count = 0
        for number, entry_wire, value in _fields(entry):
            if number == 1 and entry_wire == 2:
                try:
                    code = value.decode("ascii").lower()
                except UnicodeDecodeError as exc:
                    raise ReleaseError("Invalid GeoIP tag encoding") from exc
                if not re.fullmatch(r"[a-z0-9_.-]{1,80}", code):
                    raise ReleaseError("Invalid GeoIP tag")
            elif number == 2 and entry_wire == 2:
                _validate_cidr(value)
                count += 1
        if not code or count == 0:
            raise ReleaseError("GeoIP entry lacks a tag or CIDR")
        groups[code] = groups.get(code, 0) + count
    if not groups:
        raise ReleaseError("No GeoIP categories found in generated DAT")
    return groups


def validate_build(dat: Path, config: dict, report_path: Path,
                   previous_manifest: dict | None = None) -> dict:
    """Fail closed on malformed output, missing groups and severe regressions."""
    dat_groups = inspect_dat(dat)
    build = config.get("build", {})
    expected = {str(name).lower() for name in config.get("groups", {})}
    if build.get("include_private", True):
        expected.add("private")
    # A requested complete base must contain basic country categories.
    if build.get("country_source", "maxmind" if build.get("preserve_builtin_geoip", True) else "none") != "none":
        expected.update({"us", "cn"})
    expected.update(str(tag).lower() for tag in build.get("required_geoip_tags", []))
    min_size = int(build.get("min_geoip_bytes", 1))
    if dat.stat().st_size < min_size:
        raise ReleaseError(f"Generated GeoIP DAT is smaller than {min_size} bytes")
    country_mode = build.get(
        "country_source",
        "maxmind" if build.get("preserve_builtin_geoip", True) else "none",
    )
    if country_mode != "none":
        min_countries = int(build.get("min_country_tags", 180))
        present = sum(1 for code in dat_groups if re.fullmatch(r"[a-z]{2}", code))
        if present < min_countries:
            raise ReleaseError(
                f"Only {present} country tags in GeoIP DAT "
                f"(minimum required: {min_countries})"
            )
    missing = expected - dat_groups.keys()
    if missing:
        raise ReleaseError("Missing GeoIP tags: " + ", ".join(sorted(missing)))

    if not report_path.is_file():
        raise ReleaseError(f"Missing ASN generation report: {report_path}")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise ReleaseError("Invalid ASN generation report") from exc
    counts = {}
    for group in config.get("groups", {}):
        item = report.get(group)
        if not isinstance(item, dict) or not isinstance(item.get("cidr_count"), int):
            raise ReleaseError(f"Missing CIDR count for group {group}")
        count = item["cidr_count"]
        if count <= 0:
            raise ReleaseError(f"Empty ASN group {group}")
        counts[group] = count

    max_drop = float(build.get("max_group_drop_percent", 85))
    if not 0 <= max_drop <= 100:
        raise ReleaseError("max_group_drop_percent must be 0..100")
    previous_groups = (previous_manifest or {}).get("groups", {})
    for group, count in counts.items():
        old = previous_groups.get(group)
        if isinstance(old, int) and old > 0 and (old - count) * 100 > old * max_drop:
            raise ReleaseError(
                f"ASN group {group} shrank from {old} to {count} CIDRs "
                f"(limit: {max_drop}% drop)"
            )
    return {"counts": counts, "dat_groups": dat_groups}


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _atomic_copy(source: Path, destination: Path) -> None:
    # Copy in the same directory as the destination, then swap the inode.
    with source.open("rb") as input_file:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        try:
            with os.fdopen(descriptor, "wb") as output:
                shutil.copyfileobj(input_file, output)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(name, 0o644)
            os.replace(name, destination)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def publish(dat: Path, output_path: Path, config: dict, report_path: Path,
            *, strict_reuse=False, checkpoint=lambda _: None) -> dict:
    """Commit an immutable release; update flat compatibility paths last."""
    if output_path.name != "geoip.dat" or not output_path.is_absolute():
        raise ReleaseError("Output must be an absolute path ending in geoip.dat")
    if output_path.is_symlink():
        raise ReleaseError("Refusing symlink output_geoip_path")

    root = output_path.parent
    from publication_authority import require
    require(root, legacy=True)
    releases = root / "releases"
    # Budget a complete immutable release, flat replacement and old flat
    # backup, plus metadata. Grouping by filesystem avoids double counting
    # the reserve itself while adding simultaneous write budgets.
    require_space(config, "before GeoIP publication", [
        (releases, dat.stat().st_size + report_path.stat().st_size + MIB),
        (root, dat.stat().st_size + existing_size(output_path) + MIB),
    ])
    releases.mkdir(parents=True, exist_ok=True)
    os.chmod(releases, 0o755)
    current = root / "latest.json"
    old_manifest = None
    if current.exists():
        try:
            old_manifest = json.loads(current.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ReleaseError("Corrupted latest.json (manual intervention required)") from exc

    validation = validate_build(dat, config, report_path, old_manifest)
    checksum = sha256(dat)
    release_dir = releases / checksum

    if release_dir.exists():
        if not release_dir.is_dir() or not (release_dir / "geoip.dat").is_file():
            raise ReleaseError("Existing immutable release is incomplete")
        if sha256(release_dir / "geoip.dat") != checksum:
            raise ReleaseError("Existing immutable release hash mismatch")
        manifest = json.loads((release_dir / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("sha256") != checksum:
            raise ReleaseError("Existing release manifest mismatch")
        if strict_reuse:
            # Independent retry must not record a damaged immutable report
            # or inconsistent manifest as a successful fresh build.
            required = {"geoip.dat", "geoip.dat.sha256", "manifest.json", "report.json"}
            if ({p.name for p in release_dir.iterdir()} != required or
                    (release_dir / "geoip.dat.sha256").read_bytes() != (checksum + "\n").encode() or
                    (release_dir / "report.json").read_bytes() != report_path.read_bytes() or
                    manifest.get("size_bytes") != dat.stat().st_size or
                    manifest.get("groups") != validation["counts"] or
                    manifest.get("tags") != sorted(validation["dat_groups"])):
                raise ReleaseError("Existing immutable release metadata or report differs")
    else:
        now = datetime.now(timezone.utc).isoformat()
        manifest = {
            "schema_version": 1,
            "version": checksum,
            "sha256": checksum,
            "size_bytes": dat.stat().st_size,
            "published_at": now,
            "files": {
                "geoip": f"releases/{checksum}/geoip.dat",
                "sha256": f"releases/{checksum}/geoip.dat.sha256",
            },
            "groups": validation["counts"],
            "tags": sorted(validation["dat_groups"]),
        }
        stage = Path(tempfile.mkdtemp(prefix=".release-", dir=releases))
        try:
            _atomic_copy(dat, stage / "geoip.dat")
            _atomic_write(stage / "geoip.dat.sha256", (checksum + "\n").encode())
            _atomic_write(stage / "manifest.json", _json_bytes(manifest))
            _atomic_copy(report_path, stage / "report.json")
            os.chmod(stage, 0o755)
            checkpoint("immutable-staged")
            os.replace(stage, release_dir)
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    # Legacy flat endpoints are maintained for existing clients. Atomic file
    # swaps prevent partial reads, but not cross-request DAT/SHA pair races.
    existing_hash = sha256(output_path) if output_path.is_file() else None
    if existing_hash != checksum:
        if output_path.exists():
            _atomic_copy(output_path, output_path.with_name("geoip.dat.bak"))
        _atomic_copy(release_dir / "geoip.dat", output_path)
    checkpoint("flat-dat")
    if config.get("build", {}).get("write_sha256", True):
        _atomic_write(root / "geoip.dat.sha256", (checksum + "\n").encode())
    if config.get("build", {}).get("write_version_json", True):
        _atomic_write(root / "version.json", _json_bytes({
            "file": "geoip.dat", "sha256": checksum,
            "updated_at": manifest["published_at"],
        }))
    # This single file is the new release's atomic commit point.
    # Refresh the timestamp when reactivating an existing release hash.
    os.utime(release_dir, None)
    _atomic_write(current, _json_bytes(manifest))
    print(f"Published immutable GeoIP release: {checksum}")
    return manifest
