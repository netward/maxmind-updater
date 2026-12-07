#!/usr/bin/env python3
"""Generate ASN groups in one CSV pass and replace the text directory as a unit."""
import csv
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import yaml

BASE = Path("/opt/maxmind-updater")


def match_org(org: str, group: dict) -> bool:
    mode = group.get("mode", "contains")
    names = group.get("names", [])
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise ValueError("Group names must be non-empty strings")
    org_l = org.lower()
    if mode == "exact":
        return any(org_l == name.lower() for name in names)
    if mode == "contains":
        return any(name.lower() in org_l for name in names)
    if mode == "regex":
        return any(re.search(pattern, org, re.IGNORECASE) for pattern in names)
    raise ValueError(f"Unknown match mode: {mode}")


def generate(base=BASE, config=None, generated=None) -> None:
    if config is None:
        config = yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8"))
    csv_dir = base / "current/data"
    generated = generated if generated is not None else base / "generated"
    out_dir = generated / "text"
    report_path = generated / "report.json"
    groups = config["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ValueError("No ASN groups configured")
    for tag in groups:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", tag):
            raise ValueError(f"Unsafe ASN group name: {tag}")
    csv_files = [
        csv_dir / "GeoLite2-ASN-Blocks-IPv4.csv",
        csv_dir / "GeoLite2-ASN-Blocks-IPv6.csv",
    ]
    for path in csv_files:
        if not path.is_file():
            raise FileNotFoundError(f"Missing ASN CSV: {path}")

    networks = {name: set() for name in groups}
    matched = {name: {} for name in groups}
    for file in csv_files:
        with file.open(newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            required = {"network", "autonomous_system_organization", "autonomous_system_number"}
            if not required.issubset(set(reader.fieldnames or [])):
                raise ValueError(f"ASN CSV missing columns: {file}")
            for row in reader:
                org = (row.get("autonomous_system_organization") or "").strip()
                network = (row.get("network") or "").strip()
                if not org or not network:
                    continue
                hits = [tag for tag, group in groups.items() if match_org(org, group)]
                if not hits:
                    continue
                net = str(ipaddress.ip_network(network, strict=False))
                for tag in hits:
                    networks[tag].add(net)
                    matched[tag][org] = matched[tag].get(org, 0) + 1

    report = {}
    generated.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".asn-text-", dir=generated) as directory:
        stage = Path(directory) / "text"
        stage.mkdir()
        for tag in groups:
            cidrs = sorted(networks[tag], key=lambda item: (
                ipaddress.ip_network(item).version,
                int(ipaddress.ip_network(item).network_address),
                ipaddress.ip_network(item).prefixlen,
            ))
            if not cidrs:
                raise ValueError(f"Empty ASN group: {tag}")
            (stage / f"{tag}.txt").write_text("\n".join(cidrs) + "\n", encoding="utf-8")
            report[tag] = {
                "cidr_count": len(cidrs),
                "matched_organizations": dict(sorted(matched[tag].items())),
            }
            print(f"{tag}: {len(cidrs)} CIDRs")
        previous = generated / ".text.mmu-old"
        if previous.exists():
            raise ValueError(f"Stale ASN backup requires manual review: {previous}")
        if out_dir.exists():
            os.replace(out_dir, previous)
        try:
            os.replace(stage, out_dir)
        except Exception:
            if previous.exists():
                os.replace(previous, out_dir)
            raise
        if previous.exists():
            shutil.rmtree(previous)

    tmp = report_path.with_name(".report.json.tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, report_path)
    print(f"Report written to {report_path}")


if __name__ == "__main__":
    generate()
