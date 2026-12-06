#!/usr/bin/env python3
"""Shared GeoLite2 Country/ASN acquisition and safe extraction.

The MaxMind account credentials are inherited from the server's root-only
environment. Neither the license key nor the account ID is printed.
"""
from __future__ import annotations

import csv
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from disk_guard import require_space


ASN_EDITION = "GeoLite2-ASN-CSV"
COUNTRY_EDITION = "GeoLite2-Country-CSV"
URL_BASE = "https://download.maxmind.com/geoip/databases"
ASN_FILES = ("GeoLite2-ASN-Blocks-IPv4.csv", "GeoLite2-ASN-Blocks-IPv6.csv")
COUNTRY_FILES = (
    "GeoLite2-Country-Blocks-IPv4.csv",
    "GeoLite2-Country-Blocks-IPv6.csv",
    "GeoLite2-Country-Locations-en.csv",
)
MAX_UNCOMPRESSED_FILE = 512 * 1024 * 1024


def country_source(config: dict) -> str:
    """Retain the old preserve_builtin_geoip configuration's intent.

    Old preserve_builtin_geoip=true now means 'build countries from MaxMind',
    rather than silently relying on a missing external geoip-base.dat.
    """
    build = config.get("build", {})
    value = build.get("country_source")
    if value is None:
        value = "maxmind" if build.get("preserve_builtin_geoip", True) else "none"
    if value not in ("maxmind", "builtin", "none"):
        raise ValueError("build.country_source must be maxmind, builtin, or none")
    return value


def datasets(config: dict) -> list[tuple[str, str, str, tuple[str, ...], str]]:
    settings = config.get("maxmind", {})
    result = [(
        ASN_EDITION,
        settings.get("database_url", f"{URL_BASE}/{ASN_EDITION}/download?suffix=zip"),
        settings.get("sha256_url", f"{URL_BASE}/{ASN_EDITION}/download?suffix=zip.sha256"),
        ASN_FILES,
        "data",
    )]
    if country_source(config) == "maxmind":
        result.append((
            COUNTRY_EDITION,
            settings.get("country_database_url", f"{URL_BASE}/{COUNTRY_EDITION}/download?suffix=zip"),
            settings.get("country_sha256_url", f"{URL_BASE}/{COUNTRY_EDITION}/download?suffix=zip.sha256"),
            COUNTRY_FILES,
            "country",
        ))
    for _, url, sha_url, _, _ in result:
        if not url.startswith("https://") or not sha_url.startswith("https://"):
            raise ValueError("MaxMind database URLs must be HTTPS")
    return result


def checksum(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as file:
        for part in iter(lambda: file.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def verify_pair(archive: Path, sha_file: Path) -> str:
    if not archive.is_file() or archive.stat().st_size == 0:
        raise ValueError(f"Missing or empty database ZIP: {archive}")
    if not sha_file.is_file():
        raise ValueError(f"Missing database SHA256: {sha_file}")
    match = re.search(r"\b[a-fA-F0-9]{64}\b", sha_file.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"Cannot parse SHA256: {sha_file}")
    expected = match.group(0).lower()
    actual = checksum(archive)
    if expected != actual:
        raise ValueError(f"SHA256 mismatch for {archive.name}: {actual} != {expected}")
    return actual


def verify_downloads(base: Path, config: dict) -> None:
    for edition, _, _, _, _ in datasets(config):
        downloads = base / "downloads"
        hash_value = verify_pair(downloads / f"{edition}.zip", downloads / f"{edition}.zip.sha256")
        print(f"SHA256 OK for {edition}: {hash_value}")


def _escape_curl(value: str) -> str:
    if any(char in value for char in ("\n", "\r", "\x00")):
        raise ValueError("Invalid newline in MaxMind credentials")
    return value.replace("\\", "\\\\").replace('"', '\\"')


def download_datasets(base: Path, config: dict, account: str, license_key: str) -> None:
    if not account or not license_key:
        raise ValueError("MAXMIND_ACCOUNT_ID and MAXMIND_LICENSE_KEY are required")
    sources = datasets(config)
    downloads = base / "downloads"
    require_space(config, "before MaxMind downloads", [(downloads, 0)])
    downloads.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".maxmind-", dir=downloads) as temp:
        stage = Path(temp)
        # Keep credentials out of command arguments and out of repository files.
        auth = stage / "curl.conf"
        auth.write_text(f'user = "{_escape_curl(account + ":" + license_key)}"\n', encoding="utf-8")
        auth.chmod(0o600)
        for edition, url, sha_url, _, _ in sources:
            for source_url, suffix in ((url, ".zip"), (sha_url, ".zip.sha256")):
                require_space(config, f"before {edition}{suffix}", [(downloads, 0)])
                subprocess.run([
                    "curl", "--fail", "--show-error", "--silent", "--location",
                    "--retry", "3", "--retry-delay", "3",
                    "--connect-timeout", "20", "--max-time", "300",
                    "--config", str(auth),
                    "--output", str(stage / f"{edition}{suffix}"), source_url,
                ], check=True, env={
                    key: value for key, value in os.environ.items()
                    if key not in ("MAXMIND_ACCOUNT_ID", "MAXMIND_LICENSE_KEY")
                })
            verify_pair(stage / f"{edition}.zip", stage / f"{edition}.zip.sha256")
        # No production downloads are replaced until both editions verify.
        for edition, _, _, _, _ in sources:
            for suffix in (".zip", ".zip.sha256"):
                os.replace(stage / f"{edition}{suffix}", downloads / f"{edition}{suffix}")
    print("Downloaded and verified: " + ", ".join(source[0] for source in sources))


def _known_members(container, edition, filenames):
    members = {}
    for member in container.infolist():
        if member.is_dir():
            continue
        parts = Path(member.filename).parts
        if (len(parts) != 2 or not parts[0].startswith(edition + "_")
                or parts[1] not in filenames):
            continue
        if parts[1] in members:
            raise ValueError(f"Duplicate CSV in {edition}: {parts[1]}")
        if member.file_size > MAX_UNCOMPRESSED_FILE:
            raise ValueError(f"Too large CSV member: {parts[1]}")
        members[parts[1]] = member
    if set(members) != set(filenames):
        raise ValueError(f"{edition} archive missing: {sorted(set(filenames) - set(members))}")
    return members


def _extract_known_files(archive: Path, edition: str, filenames: tuple[str, ...], output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as container:
        members = _known_members(container, edition, filenames)
        for name in filenames:
            with container.open(members[name]) as source, (output / name).open("wb") as dest:
                shutil.copyfileobj(source, dest, 1024 * 1024)

    for name in filenames:
        with (output / name).open("r", newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            required = {"network"}
            if "Locations-" in name:
                required = {"geoname_id", "country_iso_code"}
            elif edition == ASN_EDITION:
                required = {"network", "autonomous_system_number", "autonomous_system_organization"}
            else:
                required = {"network", "geoname_id", "registered_country_geoname_id"}
            if not required.issubset(set(reader.fieldnames or [])) or next(reader, None) is None:
                raise ValueError(f"Unexpected header or empty CSV: {name}")


def extract_downloads(base: Path, config: dict) -> None:
    sources = datasets(config)
    verify_downloads(base, config)
    current = base / "current"
    work = base / "work"
    # ZIP metadata is checked against the same member allowlist and size
    # limits used during extraction. Existing CSVs remain in place.
    expected = 0
    for edition, _, _, names, _ in sources:
        with zipfile.ZipFile(base / "downloads" / f"{edition}.zip") as archive:
            expected += sum(member.file_size for member in
                            _known_members(archive, edition, names).values())
    require_space(config, "before CSV extraction", [(work, expected), (current, 0)])
    current.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".extract-", dir=work) as temp:
        stage = Path(temp)
        for edition, _, _, names, subdir in sources:
            _extract_known_files(base / "downloads" / f"{edition}.zip", edition, names, stage / subdir)
        require_space(config, "before CSV activation", [(current, 0), (work, 0)])
        # Prepare all datasets before modifying the current input directories.
        backups = []
        committed = []
        try:
            for _, _, _, _, subdir in sources:
                dst = current / subdir
                old = current / f".{subdir}.mmu-old"
                if old.exists():
                    raise ValueError(f"Stale extraction backup requires manual review: {old}")
                if dst.exists():
                    os.replace(dst, old)
                    backups.append((dst, old))
                os.replace(stage / subdir, dst)
                committed.append(dst)
        except Exception:
            for dst in reversed(committed):
                shutil.rmtree(dst)
            for dst, old in reversed(backups):
                os.replace(old, dst)
            raise
        for _, old in backups:
            shutil.rmtree(old)
    print("Extracted: " + ", ".join(source[0] for source in sources))
