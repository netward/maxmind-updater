#!/usr/bin/env python3
"""Build a self-contained DIRECT module from MaxMind, RIPE and V2Fly."""
from __future__ import annotations

import csv
import hashlib
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
import tempfile
from datetime import datetime, timezone

from geobase_release import _atomic_write, _json_bytes, _fields
from maxmind_data import country_source
from build_cache import run_cached, csv_inputs
from disk_guard import require_space, MIB

MAX_BYTES = 16 * 1024 * 1024
MAX_SOURCE = 128 * 1024 * 1024
GEOSITE_URL = "https://github.com/v2fly/domain-list-community/releases/latest/download/dlc.dat"
RIPE_URL = "https://ftp.ripe.net/pub/stats/ripencc/delegated-ripencc-extended-latest"
BUILTIN_SUFFIXES = ("ru", "xn--p1ai", "su")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def rows(path: Path, required: set[str]):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"Missing columns in {path.name}")
        yield from reader


def fetch_pair(url: str, suffix: str, algorithm: str, target: Path) -> None:
    """Stage both files; only trusted HTTPS endpoints, no MaxMind credentials."""
    def fetch(uri, output, limit):
        subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                        "--proto", "=https", "--proto-redir", "=https",
                        "--retry", "2", "--connect-timeout", "15", "--max-time", "120",
                        "--max-filesize", str(limit), "--output", str(output), uri],
                       check=True, env={k: v for k, v in os.environ.items()
                                        if k not in ("MAXMIND_ACCOUNT_ID", "MAXMIND_LICENSE_KEY")})
        if not output.is_file() or not 0 < output.stat().st_size <= limit:
            raise ValueError("Invalid source size")
    checksum_file = target.with_name(target.name + ".checksum")
    fetch(url, target, MAX_SOURCE)
    fetch(url + suffix, checksum_file, 4096)
    verify_pair(target, algorithm)


def verify_pair(target: Path, algorithm: str) -> None:
    """Verify staged source bytes against their retained upstream checksum."""
    if algorithm not in ("sha256", "md5"):
        raise ValueError("Unsupported source checksum algorithm")
    checksum_file = target.with_name(target.name + ".checksum")
    for path, limit in ((target, MAX_SOURCE), (checksum_file, 4096)):
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
            raise ValueError("Invalid source size or type")
    size = 64 if algorithm == "sha256" else 32
    hex_digest = r"([a-fA-F0-9]{" + str(size) + r"})"
    checksum_text = checksum_file.read_text(encoding="ascii").strip()
    # GNU/coreutils and raw digests, plus tagged BSD checksums used by RIPE.
    match = re.fullmatch(hex_digest + r"(?:[ \t]+[^\r\n]+)?", checksum_text)
    if not match:
        match = re.fullmatch(re.escape(algorithm.upper()) +
                             r" \([^\r\n()]+\)[ \t]*=[ \t]*" + hex_digest,
                             checksum_text)
    if not match:
        raise ValueError(f"Invalid {algorithm} source checksum: {target.name}")
    digest = hashlib.new(algorithm)
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != match.group(1).lower():
        raise ValueError(f"Source checksum mismatch: {target.name}")


def normalize_domain(value: str) -> str:
    name = value.removesuffix(".").encode("idna").decode("ascii").lower()
    if (len(name) > 253 or not all(LABEL.fullmatch(label) for label in name.split("."))
            or name.split(".")[-1].isdigit()):
        raise ValueError(f"Invalid GeoSite domain: {value[:100]}")
    return name


def domain_rules(path: Path) -> list[str]:
    """Decode compiled category-ru (includes already expanded upstream)."""
    if not 0 < path.stat().st_size <= MAX_SOURCE:
        raise ValueError("Invalid GeoSite size")
    suffixes = set(BUILTIN_SUFFIXES)
    exact = set()
    skipped = 0
    selected = 0
    for field, wire, site in _fields(path.read_bytes()):
        if (field, wire) != (1, 2):
            continue
        fields = list(_fields(site))
        if not any(n == 1 and w == 2 and v.upper() == b"CATEGORY-RU" for n, w, v in fields):
            continue
        selected += 1
        for n, w, domain in fields:
            if (n, w) != (2, 2):
                continue
            kind, value = 0, None
            for dn, dw, dv in _fields(domain):
                if (dn, dw) == (1, 0):
                    kind = dv
                elif (dn, dw) == (2, 2):
                    value = dv.decode("utf-8")
            if not value:
                raise ValueError("Empty GeoSite entry")
            if kind in (0, 1):
                # Do not silently broaden substring/regex into DNS suffixes.
                skipped += 1
                continue
            if kind not in (2, 3):
                raise ValueError("Unknown GeoSite domain type")
            name = normalize_domain(value)
            (suffixes if kind == 2 else exact).add(name)
    if selected != 1 or not (suffixes - set(BUILTIN_SUFFIXES) or exact):
        raise ValueError("Missing or empty category-ru")
    def covered(name, domains, include_self=True):
        labels = name.split(".")
        return any(".".join(labels[i:]) in domains
                   for i in range(0 if include_self else 1, len(labels)))
    suffixes = {name for name in suffixes if not covered(name, suffixes, False)}
    exact = {name for name in exact if not covered(name, suffixes)}
    print(f"GeoSite category-ru: {len(suffixes)} suffixes, {len(exact)} exact domains; "
          f"{skipped} keyword/regex entries not exported")
    return [f"DOMAIN-SUFFIX,{name},DIRECT" for name in sorted(suffixes)] + [
        f"DOMAIN,{name},DIRECT" for name in sorted(exact)]


def registered_resources(path: Path):
    """RIPE delegated extended format: registry|cc|type|start|value|date|status."""
    asns = set()
    networks = {4: set(), 6: set()}
    with path.open(encoding="ascii") as stream:
        for line in stream:
            fields = line.rstrip("\r\n").split("|")
            if len(fields) < 7 or fields[:2] != ["ripencc", "RU"]:
                continue
            _, _, kind, start, value, _, status = fields[:7]
            if status not in ("allocated", "assigned"):
                continue
            count = int(value)
            if kind == "asn":
                first = int(start)
                if first <= 0 or count <= 0 or count > 100000 or first + count > 2**32:
                    raise ValueError("Invalid RIPE ASN range")
                asns.update(range(first, first + count))
            elif kind == "ipv4":
                first = ipaddress.IPv4Address(start)
                if count <= 0 or int(first) + count > 2**32:
                    raise ValueError("Invalid RIPE IPv4 range")
                last = ipaddress.IPv4Address(int(first) + count - 1)
                networks[4].update(ipaddress.summarize_address_range(first, last))
            elif kind == "ipv6":
                net = ipaddress.IPv6Network(f"{start}/{count}", strict=True)
                if net.prefixlen == 0:
                    raise ValueError("Invalid RIPE IPv6 range")
                networks[6].add(net)
    if not asns or not networks[4] or not networks[6]:
        raise ValueError("Incomplete RIPE RU resources")
    print(f"RIPE RU: {len(asns)} ASN, {len(networks[4])} IPv4, {len(networks[6])} IPv6 networks")
    return asns, networks


def render(country_dir: Path, asn_dir: Path, geosite: Path, ripe: Path) -> bytes:
    domains = domain_rules(geosite)
    asns, allocated = registered_resources(ripe)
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

    lines = ["#!name=🇷🇺 Traffic Rules",
             "#!desc=Russian domains and IP networks from GeoSite, MaxMind and RIPE",
             "", "[Rule]", *domains, ""]
    for version in (4, 6):
        country = set()
        asn_nets = set()
        def checked_net(value):
            net = ipaddress.ip_network(value, strict=True)
            if net.version != version or net.prefixlen == 0:
                raise ValueError("Invalid network family or default route")
            return net
        path = country_dir / f"GeoLite2-Country-Blocks-IPv{version}.csv"
        for row in rows(path, {"network", "geoname_id", "registered_country_geoname_id"}):
            if (row["geoname_id"] in ru_ids or row["registered_country_geoname_id"] in ru_ids):
                country.add(checked_net(row["network"]))
        path = asn_dir / f"GeoLite2-ASN-Blocks-IPv{version}.csv"
        for row in rows(path, {"network", "autonomous_system_number"}):
            if row["autonomous_system_number"] and int(row["autonomous_system_number"]) in asns:
                asn_nets.add(checked_net(row["network"]))
        if not country or not asn_nets:
            raise ValueError(f"Missing RU IPv{version} country or ASN networks")
        networks = country | asn_nets | allocated[version]
        collapsed = list(ipaddress.collapse_addresses(networks))
        if any(net.prefixlen == 0 for net in collapsed):
            raise ValueError("RU networks unexpectedly cover the entire address family")
        kind = "IP-CIDR"  # Shadowrocket uses IP-CIDR for both address families.
        lines.append(f"# RU IPv{version}: geolocation, registration and ASN union")
        lines.extend(f"{kind},{net},DIRECT,no-resolve" for net in collapsed)
        lines.append("")
        print(f"Module IPv{version}: {len(country)} country, {len(asn_nets)} ASN, "
              f"{len(allocated[version])} RIPE, {len(collapsed)} output CIDRs")
    result = ("\n".join(lines).rstrip() + "\n").encode("utf-8")
    if len(result) > MAX_BYTES:
        raise ValueError("Generated module exceeds 16 MiB")
    return result


def publish_module(content: bytes, root: Path, config: dict | None = None) -> dict:
    from publication_authority import require
    require(root, legacy=True)
    checksum = hashlib.sha256(content).hexdigest()
    releases = root / "module-releases"
    require_space(config if config is not None else {}, "before module publication", [
        (releases, len(content) + MIB), (root, len(content) + MIB),
    ])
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
    os.utime(release, None)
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
    from publication_authority import require
    require(root, legacy=True)
    # Keep external datasets on the same managed private staging filesystem
    # as CSV extraction; never require a large reserve on a small /tmp tmpfs.
    work = base / "work"
    require_space(config, "before module source downloads", [(work, MAX_SOURCE + 4096)])
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".mmu-ru-module-", dir=work) as directory:
        stage = Path(directory)
        geosite = stage / "dlc.dat"
        ripe = stage / "delegated-ripencc"
        fetch_pair(GEOSITE_URL, ".sha256sum", "sha256", geosite)
        require_space(config, "before RIPE download", [(stage, MAX_SOURCE + 4096)])
        fetch_pair(RIPE_URL, ".md5", "md5", ripe)
        inputs = csv_inputs(base, config)
        inputs.update({"geosite": geosite, "ripe": ripe})
        run_cached(base, config, "module", inputs, lambda: publish_module(
            render(base / "current/country", base / "current/data", geosite, ripe), root, config))


if __name__ == "__main__":
    import yaml
    base = Path("/opt/maxmind-updater")
    try:
        run(base, yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8")))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Module generation rejected: {exc}") from exc
