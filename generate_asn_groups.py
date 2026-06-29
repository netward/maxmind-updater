#!/usr/bin/env python3
import csv
import json
import re
import ipaddress
import yaml
from pathlib import Path

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))

CSV_DIR = BASE / "current/data"
OUT_DIR = BASE / "generated/text"
REPORT = BASE / "generated/report.json"

OUT_DIR.mkdir(parents=True, exist_ok=True)

csv_files = [
    CSV_DIR / "GeoLite2-ASN-Blocks-IPv4.csv",
    CSV_DIR / "GeoLite2-ASN-Blocks-IPv6.csv",
]

for f in csv_files:
    if not f.exists():
        raise SystemExit(f"CSV file not found: {f}")

def match_org(org: str, group: dict) -> bool:
    mode = group.get("mode", "contains")
    names = group.get("names", [])
    org_l = org.lower()

    if mode == "exact":
        return any(org_l == name.lower() for name in names)

    if mode == "contains":
        return any(name.lower() in org_l for name in names)

    if mode == "regex":
        return any(re.search(pattern, org, re.IGNORECASE) for pattern in names)

    raise ValueError(f"Unknown match mode: {mode}")

def sort_networks(networks):
    parsed = []
    for n in networks:
        net = ipaddress.ip_network(n, strict=False)
        parsed.append(net)

    parsed.sort(key=lambda x: (x.version, int(x.network_address), x.prefixlen))
    return [str(x) for x in parsed]

report = {}

for tag, group in CONFIG["groups"].items():
    cidrs = set()
    matched_orgs = {}

    for csv_file in csv_files:
        with csv_file.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)

            for row in reader:
                org = row.get("autonomous_system_organization") or ""
                network = row.get("network") or ""

                if not org or not network:
                    continue

                if match_org(org, group):
                    # Validate CIDR
                    ipaddress.ip_network(network, strict=False)
                    cidrs.add(network)
                    matched_orgs[org] = matched_orgs.get(org, 0) + 1

    sorted_cidrs = sort_networks(cidrs)

    out_file = OUT_DIR / f"{tag}.txt"
    out_file.write_text("\n".join(sorted_cidrs) + "\n", encoding="utf-8")

    report[tag] = {
        "cidr_count": len(sorted_cidrs),
        "matched_organizations": dict(sorted(matched_orgs.items()))
    }

    print(f"{tag}: {len(sorted_cidrs)} CIDRs -> {out_file}")

REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"Report written to {REPORT}")
