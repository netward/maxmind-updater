#!/usr/bin/env python3
"""Private full-range organization-policy evaluation. Never publishes."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
import sys

from compare_providers import groups_from, matcher, maxmind, ipinfo, interval_segments
from reconcile_providers import identity, open_evidence

COUNTS = ("both", "maxmind_only", "ipinfo_only")
REASONS = ("missing_maxmind_asn", "different_asn", "same_asn", "ambiguous_group")


def normal_name(name):
    return name.strip().casefold()


def load_rules(policy, groups):
    if (not isinstance(policy, dict) or set(policy) != {"schema_version", "rules"}
            or type(policy["schema_version"]) is not int or policy["schema_version"] != 1
            or not isinstance(policy["rules"], list)):
        raise ValueError("Invalid organization policy schema")
    rules = {}
    for rule in policy["rules"]:
        if not isinstance(rule, dict) or set(rule) != {"group", "asn", "names", "reason"}:
            raise ValueError("Invalid organization rule fields")
        tag, number, names, reason = (rule[k] for k in ("group", "asn", "names", "reason"))
        if not isinstance(tag, str) or tag not in groups or type(number) is not int or not 1 <= number <= 4294967295:
            raise ValueError("Unknown group or invalid ASN")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Rule must have a reason")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError("Invalid exact aliases")
        for name in names:
            key = number, normal_name(name)
            if key in rules:
                raise ValueError("Duplicate ASN/name rule")
            rules[key] = tag
    return rules


def classifier(groups, policy):
    rules = load_rules(policy, groups)
    match = matcher(groups)

    @lru_cache(maxsize=131072)
    def classify(number, name):
        if number is None:
            return frozenset(), frozenset()
        raw = match(name)
        alias = rules.get((number, normal_name(name or "")))
        return raw, raw | {alias} if alias is not None else raw

    return classify


def coverage_add(target, a, b, size):
    for tag in a | b:
        target[tag]["both" if tag in a and tag in b else
                    "maxmind_only" if tag in a else "ipinfo_only"] += size


def evaluate(left, right, classify, tags):
    before, after, added, pending = ({tag: Counter() for tag in tags} for _ in range(4))
    totals = Counter()
    for start, end, x, y in interval_segments(left, right):
        size = end - start + 1
        lx, nx = x if x is not None else (None, "")
        ly, ny = y if y is not None else (None, "")
        rx, gx = classify(lx, nx)
        ry, gy = classify(ly, ny)
        coverage_add(before, rx, ry, size)
        coverage_add(after, gx, gy, size)
        for tag in gx - rx:
            added[tag]["maxmind"] += size
        for tag in gy - ry:
            added[tag]["ipinfo"] += size
        ambiguous = len(gx) > 1 or len(gy) > 1
        if ambiguous:
            totals["ambiguous_group"] += size
        if lx is not None and ly is not None and lx != ly:
            totals["different_asn"] += size
            if gx and gx == gy:
                totals["different_asn_same_groups"] += size
        for tag in gy - gx:
            reason = ("ambiguous_group" if ambiguous else "missing_maxmind_asn" if lx is None
                      else "same_asn" if lx == ly else "different_asn")
            pending[tag][reason] += size

    def encoded(c, keys):
        return {k: str(c[k]) for k in keys}
    return {
        "totals": encoded(totals, ("ambiguous_group", "different_asn", "different_asn_same_groups")),
        "groups": {
            tag: {
                "before": encoded(before[tag], COUNTS),
                "after": encoded(after[tag], COUNTS),
                "alias_added": encoded(added[tag], ("maxmind", "ipinfo")),
                "ipinfo_only_reasons": encoded(pending[tag], REASONS),
                "baseline_maxmind_addresses": str(before[tag]["both"] + before[tag]["maxmind_only"]),
                "proposed_maxmind_addresses": str(after[tag]["both"] + after[tag]["maxmind_only"]),
            } for tag in tags
        },
    }


def run(base, database, config, policy):
    groups = groups_from(config)
    classify = classifier(groups, policy)
    result = {"schema_version": 1, "policy": "organization-shadow-no-promotion",
              "organization_rules": policy, "groups": groups, "families": {}}
    with ExitStack() as stack:
        db, metadata = open_evidence(stack, database, "ipinfo-lite", True)
        result["ipinfo"] = metadata
        for family in (4, 6):
            print(f"Evaluating organization policy IPv{family}", file=sys.stderr, flush=True)
            left = sorted(maxmind(base, family, "asn", identity), key=lambda r: (r[0], r[1]))
            if not left:
                raise ValueError("Empty MaxMind ASN input")
            result["families"][str(family)] = evaluate(
                left, ipinfo(db, family, "asn", identity), classify, groups)
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("maxmind", "ipinfo", "config", "policy"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        print(json.dumps(run(args.maxmind, args.ipinfo, config, policy), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        raise SystemExit(f"Organization policy rejected: {exc}") from exc


if __name__ == "__main__":
    main()
