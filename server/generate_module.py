#!/usr/bin/env python3
"""Generate a Shadowrocket module from a locally supplied, ordered template.

The operator owns domain rules and explicit IP exceptions. MaxMind ASN
networks are added only for explicitly selected groups, before section 07.
The module has its own content-addressed release, independent of geoip.dat.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime, timezone

from geobase_release import _atomic_write, _json_bytes

MAX_BYTES = 16 * 1024 * 1024
MARKER = "# 07. Original Russian whitelist IP ranges (exact IPv4 union)"


def render(template: Path, text_dir: Path, groups: list[str]) -> bytes:
    if not isinstance(groups, list) or not all(
        isinstance(g, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", g)
        for g in groups
    ) or len(set(groups)) != len(groups):
        raise ValueError("module.proxy_asn_groups must contain unique ASN group names")
    if not template.is_file() or not 0 < template.stat().st_size <= MAX_BYTES:
        raise ValueError("Missing, empty or oversized Shadowrocket template")
    lines = template.read_text(encoding="utf-8-sig").splitlines()
    if not lines or not lines[0].startswith("#!name=") or lines.count("[Rule]") != 1:
        raise ValueError("Expected Shadowrocket module header and one [Rule] section")
    if lines.count(MARKER) != 1:
        raise ValueError("Expected exactly one section 07 insertion marker")
    if any(line.startswith("[") and line != "[Rule]" for line in lines):
        raise ValueError("Only rule-only Shadowrocket templates are supported")
    if next((line for line in reversed(lines) if line and not line.startswith("#")), "") != "GEOIP,RU,DIRECT":
        raise ValueError("Expected GEOIP,RU,DIRECT as the final fallback rule")
    for line in lines:
        if not line or line.startswith("#") or line == "[Rule]":
            continue
        parts = line.split(",")
        if len(parts) < 3 or parts[2] not in ("DIRECT", "PROXY"):
            raise ValueError(f"Unsupported template rule: {line[:100]}")
        if parts[0] in ("IP-CIDR", "IP-CIDR6"):
            net = ipaddress.ip_network(parts[1], strict=True)
            if net.version != (4 if parts[0] == "IP-CIDR" else 6):
                raise ValueError("IP rule family mismatch")
            if parts[3:] != ["no-resolve"]:
                raise ValueError("IP rules must use no-resolve")
        elif parts[0] not in ("DOMAIN", "DOMAIN-SUFFIX", "USER-AGENT", "GEOIP") or len(parts) != 3:
            raise ValueError(f"Unsupported template rule: {line[:100]}")

    if groups:
        index = lines.index(MARKER)
        seen = set(lines)
        extra = ["# Automatically generated MaxMind ASN PROXY ranges"]
        networks = {4: set(), 6: set()}
        for group in groups:
            path = text_dir / f"{group}.txt"
            if not path.is_file():
                raise ValueError(f"Missing generated ASN group: {group}")
            group_nets = [ipaddress.ip_network(value, strict=True)
                          for value in path.read_text(encoding="utf-8").splitlines()
                          if value.strip()]
            if not group_nets or any(net.prefixlen == 0 for net in group_nets):
                raise ValueError(f"Empty or unsafe ASN group: {group}")
            for net in group_nets:
                networks[net.version].add(net)
        for version in (4, 6):
            kind = "IP-CIDR" if version == 4 else "IP-CIDR6"
            for net in ipaddress.collapse_addresses(networks[version]):
                rule = f"{kind},{net},PROXY,no-resolve"
                if rule not in seen:
                    extra.append(rule)
        lines[index:index] = extra + [""]
    result = ("\n".join(lines) + "\n").encode("utf-8")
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
    template = Path(options.get("template_path", str(base / "base/module-template.txt")))
    if not template.is_absolute():
        raise ValueError("module.template_path must be absolute")
    root = Path(config["paths"]["output_geoip_path"]).parent
    content = render(template, base / "generated/text", options.get("proxy_asn_groups", []))
    publish_module(content, root)


if __name__ == "__main__":
    import yaml
    base = Path("/opt/maxmind-updater")
    try:
        run(base, yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8")))
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Module generation rejected: {exc}") from exc
