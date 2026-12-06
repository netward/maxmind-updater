#!/usr/bin/env python3
"""Export Russian domain suffixes and MaxMind geolocated RU IPv4/IPv6 ranges."""
from __future__ import annotations

import csv
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
import tempfile
from datetime import datetime, timezone

from geobase_release import _atomic_write, _json_bytes
from maxmind_data import country_source

MAX_BYTES = 16 * 1024 * 1024
MAX_DOMAINS_BYTES = 1024 * 1024
BUILTIN_SUFFIXES = ("ru", "xn--p1ai", "su")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def rows(path: Path, required: set[str]):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"Missing columns in {path.name}")
        yield from reader


def domain_suffixes(path: Path) -> list[str]:
    """Read operator-owned suffixes, normalize IDN, reject rule injection."""
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_DOMAINS_BYTES:
        raise ValueError(f"Missing, empty or oversized domain list: {path}")
    extra = set()
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        domain = line.strip()
        if not domain or domain.startswith("#"):
            continue
        try:
            domain = domain.removesuffix(".").encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError(f"Invalid domain at line {number}") from exc
        if (len(domain) > 253 or not all(LABEL.fullmatch(label) for label in domain.split("."))
                or domain.split(".")[-1].isdigit()):
            raise ValueError(f"Invalid domain suffix at line {number}")
        if any(domain == zone or domain.endswith("." + zone) for zone in BUILTIN_SUFFIXES):
            continue
        extra.add(domain)
    if not extra:
        raise ValueError("Domain list contains no additional suffixes")
    return [*BUILTIN_SUFFIXES, *sorted(extra)]


def render(country_dir: Path, domains_path: Path) -> bytes:
    suffixes = domain_suffixes(domains_path)
    locations = country_dir / "GeoLite2-Country-Locations-en.csv"
    ru_ids = set()
    for row in rows(locations, {"geoname_id", "country_iso_code"}):
        if row["country_iso_code"] == "RU":
            identifier = row["geoname_id"]
            if not identifier or not identifier.isdecimal():
                raise ValueError("Invalid RU geoname_id")
            ru_ids.add(identifier)
    if not ru_ids:
        raise ValueError("No RU country locations")

    lines = [
        "#!name=RU DIRECT",
        "#!desc=Russian service domains and MaxMind GeoLite2 Country RU networks",
        "",
        "[Rule]",
        *[f"DOMAIN-SUFFIX,{suffix},DIRECT" for suffix in suffixes],
        "",
    ]
    for version in (4, 6):
        path = country_dir / f"GeoLite2-Country-Blocks-IPv{version}.csv"
        networks = set()
        for row in rows(path, {"network", "geoname_id"}):
            # Registration and represented country are not geolocation.
            if row["geoname_id"] not in ru_ids:
                continue
            net = ipaddress.ip_network(row["network"], strict=True)
            if net.version != version or net.prefixlen == 0:
                raise ValueError(f"Invalid RU network in {path.name}")
            networks.add(net)
        if not networks:
            raise ValueError(f"No RU IPv{version} networks; refusing incomplete module")
        collapsed = list(ipaddress.collapse_addresses(networks))
        if any(net.prefixlen == 0 for net in collapsed):
            raise ValueError("RU networks unexpectedly cover the entire address family")
        kind = "IP-CIDR" if version == 4 else "IP-CIDR6"
        lines.append(f"# MaxMind RU IPv{version}")
        lines.extend(f"{kind},{net},DIRECT,no-resolve" for net in collapsed)
        lines.append("")
        print(f"Module RU IPv{version}: {len(networks)} input CIDRs, {len(collapsed)} output CIDRs")
    result = ("\n".join(lines).rstrip() + "\n").encode("utf-8")
    if len(result) > MAX_BYTES:
        raise ValueError("Generated module exceeds 16 MiB")
    return result


def publish_module(content: bytes, root: Path) -> dict:
    checksum = hashlib.sha256(content).hexdigest()
    releases = root / "module-releases"
    releases.mkdir(parents=True, exist_ok=True)
    os.chmod(releases, 0o755)
    release = releases / checksum
    manifest = {
        "schema_version": 1,
        "version": checksum,
        "sha256": checksum,
        "size_bytes": len(content),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "files": {"module": f"module-releases/{checksum}/module.txt",
                  "sha256": f"module-releases/{checksum}/module.txt.sha256"},
    }
    checksum_bytes = (checksum + "\n").encode("ascii")
    if release.exists():
        if ((release / "module.txt").read_bytes() != content or
                (release / "module.txt.sha256").read_bytes() != checksum_bytes):
            raise ValueError("Existing immutable module release is corrupt")
        original = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        if any(original.get(key) != manifest[key] for key in manifest if key != "published_at"):
            raise ValueError("Existing module manifest mismatch")
        manifest = original
    else:
        with tempfile.TemporaryDirectory(prefix=".module-", dir=releases) as directory:
            stage = Path(directory) / "release"
            stage.mkdir(mode=0o755)
            _atomic_write(stage / "module.txt", content)
            _atomic_write(stage / "module.txt.sha256", checksum_bytes)
            _atomic_write(stage / "manifest.json", _json_bytes(manifest))
            os.chmod(stage, 0o755)
            os.replace(stage, release)
    _atomic_write(root / "module.txt", content)
    _atomic_write(root / "module.txt.sha256", checksum_bytes)
    _atomic_write(root / "module-latest.json", _json_bytes(manifest))
    print(f"Published immutable Shadowrocket module: {checksum} ({len(content)} bytes)")
    return manifest


def run(base: Path, config: dict) -> None:
    options = config.get("module", {})
    if not isinstance(options, dict) or type(options.get("enabled", False)) is not bool:
        raise ValueError("module.enabled must be a YAML boolean")
    if not options.get("enabled", False):
        return
    if country_source(config) != "maxmind":
        raise ValueError("RU module requires build.country_source: maxmind")
    root = Path(config["paths"]["output_geoip_path"]).parent
    domain_path = options.get("domains_path", str(base / "base/ru-domains.txt"))
    if not isinstance(domain_path, str) or not Path(domain_path).is_absolute():
        raise ValueError("module.domains_path must be an absolute file path")
    content = render(base / "current/country", Path(domain_path))
    publish_module(content, root)


if __name__ == "__main__":
    import yaml
    base = Path("/opt/maxmind-updater")
    try:
        run(base, yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8")))
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Module generation rejected: {exc}") from exc
