#!/usr/bin/env python3
"""Read-only MaxMind/IPinfo comparison of exact address coverage."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from functools import lru_cache
import ipaddress
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing
import sys

from import_evidence import asn, country

DEFAULT_GROUPS = {name: {"mode": "contains", "names": names} for name, names in {
    "google": ["Google"], "apple": ["Apple"], "amazon": ["Amazon", "AWS"],
    "cloudflare": ["Cloudflare"], "microsoft": ["Microsoft", "Azure", "GitHub"],
    "meta": ["Meta", "Facebook"], "telegram": ["Telegram"],
}.items()}


def groups_from(config):
    groups = dict(DEFAULT_GROUPS)
    groups.update(config.get("groups", {}))
    for tag, group in groups.items():
        if not isinstance(group, dict) or group.get("mode", "contains") not in ("contains", "exact", "regex"):
            raise ValueError(f"Invalid group: {tag}")
        names = group.get("names")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
            raise ValueError(f"Invalid names: {tag}")
    return groups


def matcher(groups):
    @lru_cache(maxsize=131072)
    def match(name):
        name = (name or "").strip()
        result = set()
        for tag, group in groups.items():
            mode = group.get("mode", "contains")
            if mode == "exact":
                hit = any(name.lower() == n.lower() for n in group["names"])
            elif mode == "regex":
                hit = any(re.search(n, name, re.I) for n in group["names"])
            else:
                hit = any(n.lower() in name.lower() for n in group["names"])
            if hit:
                result.add(tag)
        return frozenset(result)
    return match


def csv_rows(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"Missing columns in {path.name}")
        yield from reader


def maxmind(base, family, field, match):
    current = base / "current"
    if field == "country":
        locations = {r["geoname_id"]: country(r["country_iso_code"])
                     for r in csv_rows(current / "country/GeoLite2-Country-Locations-en.csv",
                                       {"geoname_id", "country_iso_code"})}
        path = current / f"country/GeoLite2-Country-Blocks-IPv{family}.csv"
        for row in csv_rows(path, {"network", "geoname_id"}):
            net = ipaddress.ip_network(row["network"], strict=True)
            if net.version != family:
                raise ValueError("Wrong address family")
            # Physical geolocation only, not registered_country_geoname_id.
            label = locations.get(row["geoname_id"])
            yield int(net.network_address), int(net.broadcast_address), label
    else:
        path = current / f"data/GeoLite2-ASN-Blocks-IPv{family}.csv"
        for row in csv_rows(path, {"network", "autonomous_system_number", "autonomous_system_organization"}):
            net = ipaddress.ip_network(row["network"], strict=True)
            if net.version != family:
                raise ValueError("Wrong address family")
            label = (asn(row["autonomous_system_number"]), match(row["autonomous_system_organization"]))
            yield int(net.network_address), int(net.broadcast_address), label


def ipinfo(db, family, field, match):
    for start, end, cc, number, name in db.execute(
            "SELECT ip_start,ip_end,country,asn,as_name FROM evidence "
            "WHERE family=? ORDER BY ip_start", (family,)):
        if len(start) != (4 if family == 4 else 16) or len(end) != len(start):
            raise ValueError("Malformed IPinfo address bounds")
        label = cc if field == "country" else (number, match(name))
        yield int.from_bytes(start, "big"), int.from_bytes(end, "big"), label


def coalesce(records):
    """Normalize adjacent/equal overlapping labels. Reject ambiguous source overlaps."""
    prev = None
    for start, end, label in records:
        if start > end:
            raise ValueError("Invalid address interval")
        if prev is None:
            prev = (start, end, label)
            continue
        a, b, old = prev
        if start < a:
            raise ValueError("Source intervals not ordered")
        if start <= b and label != old:
            raise ValueError("Conflicting overlap within one provider; no implicit precedence")
        if start <= b + 1 and label == old:
            prev = (a, max(b, end), old)
        else:
            yield prev
            prev = (start, end, label)
    if prev is not None:
        yield prev


def interval_segments(left, right):
    """Linear two-pointer partition of the union; None indicates absent row."""
    a, b = iter(coalesce(left)), iter(coalesce(right))
    x, y = next(a, None), next(b, None)
    while x is not None or y is not None:
        if y is None or (x is not None and x[1] < y[0]):
            yield x[0], x[1], x[2], None
            x = next(a, None)
        elif x is None or y[1] < x[0]:
            yield y[0], y[1], None, y[2]
            y = next(b, None)
        else:
            start = max(x[0], y[0])
            if x[0] < start:
                yield x[0], start - 1, x[2], None
            if y[0] < start:
                yield y[0], start - 1, None, y[2]
            end = min(x[1], y[1])
            yield start, end, x[2], y[2]
            x = next(a, None) if x[1] == end else (end+1, x[1], x[2])
            y = next(b, None) if y[1] == end else (end+1, y[1], y[2])


def segments(left, right):
    for start, end, x, y in interval_segments(left, right):
        yield end - start + 1, x, y


def coverage(counter):
    both = counter["both"]
    left, right = counter["maxmind"], counter["ipinfo"]
    # Decimal strings preserve exact 128-bit counts in all JSON clients.
    return {k: str(v) for k, v in {
        "maxmind": left, "ipinfo": right, "intersection": both,
        "maxmind_only": left-both, "ipinfo_only": right-both,
        "union": left+right-both}.items()}


def compare(left, right, field, groups=()):
    totals = Counter()
    categories = {tag: Counter() for tag in (("RU",) if field == "country" else groups)}
    seen_a, seen_b = set(), set()
    for size, x, y in segments(left, right):
        if field == "asn":
            lx, gx = x if x is not None else (None, frozenset())
            ly, gy = y if y is not None else (None, frozenset())
        else:
            lx, ly = x, y
            gx = {"RU"} if x == "RU" else set()
            gy = {"RU"} if y == "RU" else set()
        if lx is not None:
            seen_a.add(lx)
        if ly is not None:
            seen_b.add(ly)
        if lx is not None and ly is not None:
            totals["same" if lx == ly else "different"] += size
        elif lx is not None:
            totals["maxmind_only_known"] += size
        elif ly is not None:
            totals["ipinfo_only_known"] += size
        else:
            totals["neither_known_within_input_union"] += size
        for tag in gx | gy:
            if tag in gx:
                categories[tag]["maxmind"] += size
            if tag in gy:
                categories[tag]["ipinfo"] += size
            if tag in gx and tag in gy:
                categories[tag]["both"] += size
    result = {"address_counts": {k: str(totals[k]) for k in (
        "same", "different", "maxmind_only_known", "ipinfo_only_known",
        "neither_known_within_input_union")},
        "categories": {tag: coverage(counts) for tag, counts in categories.items()},
        "distinct_labels": {"maxmind": len(seen_a), "ipinfo": len(seen_b),
                            "shared": len(seen_a & seen_b),
                            "maxmind_only": sorted(seen_a-seen_b),
                            "ipinfo_only": sorted(seen_b-seen_a)}}
    return result


def run(base, database, config):
    groups = groups_from(config)
    match = matcher(groups)
    result = {"schema_version": 1,
              "country_semantics": "geoname_id geolocation; no registration/ASN union",
              "groups": groups, "families": {}}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        source = db.execute("SELECT source,input_sha256,checksum_matched FROM dataset").fetchall()
        if len(source) != 1 or source[0][0] != "ipinfo-lite" or source[0][2] != 1:
            raise ValueError("Expected checksum-verified IPinfo Lite evidence")
        result["ipinfo_sha256"] = source[0][1]
        for family in (4, 6):
            output = {}
            for field in ("country", "asn"):
                print(f"Comparing IPv{family} {field}", file=sys.stderr, flush=True)
                # MaxMind is much smaller; IPinfo streams via its address index.
                left = sorted(maxmind(base, family, field, match), key=lambda r: (r[0], r[1]))
                if not left:
                    raise ValueError(f"Empty MaxMind IPv{family} {field}")
                output[field] = compare(left, ipinfo(db, family, field, match), field, groups)
            result["families"][str(family)] = output
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maxmind", type=Path, required=True, help="directory containing current/data and current/country")
    parser.add_argument("--ipinfo", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        print(json.dumps(run(args.maxmind, args.ipinfo, config), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        raise SystemExit(f"Comparison rejected: {exc}") from exc


if __name__ == "__main__":
    main()
