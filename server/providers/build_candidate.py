#!/usr/bin/env python3
"""Build a private baseline and BGP-confirmed candidate DAT, never publish."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from itertools import groupby
import ipaddress
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import fcntl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_inputs import build_inputs
from maxmind_data import country_source
from geobase_release import _fields, sha256, validate_build
from compare_providers import groups_from, maxmind, ipinfo, interval_segments
from organization_policy import classifier
from reconcile_providers import address, identity, open_evidence
from fetch_providers import private_dir


def union(ranges):
    result = []
    for a, b in sorted(ranges):
        if a > b:
            raise ValueError("Invalid interval")
        if result and a <= result[-1][1] + 1:
            result[-1] = (result[-1][0], max(result[-1][1], b))
        else:
            result.append((a, b))
    return result


def route_records(db, family, vrps=None, rpki_mode="off", relevant=None, rpki_counts=None, *, rpki_ranges=None):
    """Collapse all observations of a prefix; ambiguous origin remains unknown."""
    from bisect import bisect_left
    ends = [b for _, b in rpki_ranges] if rpki_ranges is not None else None
    bits = 32 if family == 4 else 128
    query = ("SELECT ip_start,ip_end,prefix_length,origin_groups FROM evidence "
             "WHERE family=? ORDER BY ip_start,prefix_length")
    for (raw, length), rows in groupby(db.execute(query, (family,)), lambda r: (r[0], r[2])):
        if len(raw) != bits // 8 or type(length) is not int or not 0 <= length <= bits:
            raise ValueError("Malformed BGP prefix")
        start = int.from_bytes(raw, "big")
        size = 1 << (bits - length)
        end = start + size - 1
        if start % size:
            raise ValueError("Noncanonical BGP prefix")
        origins = set()
        for _, last, _, payload in rows:
            if len(last) != bits // 8 or int.from_bytes(last, "big") != end:
                raise ValueError("Invalid BGP prefix bounds")
            groups = json.loads(payload)
            if not isinstance(groups, list) or not groups:
                raise ValueError("Missing origin groups")
            for g in groups:
                if not isinstance(g, list) or not g or any(type(n) is not int or not 1 <= n <= 4294967295 for n in g):
                    raise ValueError("Invalid origin group")
                origins.add(tuple(g))
        if length == 0:
            continue
        origin = None
        if len(origins) == 1:
            g = next(iter(origins))
            if len(g) == 1:
                n = g[0]
                if n != 23456 and not 64512 <= n <= 65535 and n < 4200000000:
                    origin = n
        # Every covering or more-specific route intersecting prepared additions
        # must still be validated; unrelated routes cannot affect that scope.
        intersects = True
        if ends is not None:
            index = bisect_left(ends, start)
            intersects = index < len(ends) and rpki_ranges[index][0] <= end
        if vrps is not None and origin is not None and intersects and (relevant is None or origin in relevant):
            status = vrps.validate(family, start, length, origin)
            if rpki_counts is not None:
                rpki_counts[status] += 1
            if status == "invalid" or (rpki_mode == "require_valid" and status != "valid"):
                origin = None  # mask parent, do not delete the more-specific route
        yield start, end, origin


def effective_routes(records):
    """Disjoint longest-prefix intervals, streaming with nesting stack.
    An ambiguous more-specific route masks any unambiguous parent.
    """
    stack = []
    cursor = None
    previous = -1
    for start, end, origin in records:
        if start < previous or end < start:
            raise ValueError("Unordered BGP routes")
        previous = start
        while stack and stack[-1][1] < start:
            _, stop, label = stack.pop()
            if cursor <= stop:
                yield cursor, stop, label
                cursor = stop + 1
        if stack:
            if end > stack[-1][1]:
                raise ValueError("Non-nested BGP overlap")
            if cursor < start:
                yield cursor, start - 1, stack[-1][2]
        cursor = start
        stack.append((start, end, origin))
    while stack:
        _, stop, label = stack.pop()
        if cursor <= stop:
            yield cursor, stop, label
            cursor = stop + 1


def confirm(candidates, routes):
    """Return only exact subranges with the requested unique origin."""
    for a, b, candidate, observed in interval_segments(candidates, routes):
        if candidate is not None and candidate[0] == observed:
            yield a, b, candidate


def baseline_and_candidates(left, right, classify, tags):
    baseline = {tag: [] for tag in tags}
    candidates = []
    for a, b, x, y in interval_segments(left, right):
        lx, nx = x if x is not None else (None, "")
        ly, ny = y if y is not None else (None, "")
        # Preserve the existing MaxMind name-based behavior for the baseline.
        if lx is None and nx:
            raise ValueError("Named MaxMind interval without ASN; review baseline")
        raw, _ = classify(lx, nx)
        for tag in raw:
            baseline[tag].append((a, b))
        _, gy = classify(ly, ny)
        if lx is None and ly is not None and not raw and len(gy) == 1:
            candidates.append((a, b, (ly, next(iter(gy)))))
    return {tag: union(r) for tag, r in baseline.items()}, candidates


def read_dat(path):
    """Read actual DAT coverage, not just CIDR counts."""
    if not path.is_file() or not 0 < path.stat().st_size <= 512 * 1024**2:
        raise ValueError("Missing or oversized DAT")
    tags = {}
    for field, wire, entry in _fields(path.read_bytes()):
        if field != 1 or wire != 2:
            continue
        code = None
        ranges = {4: [], 6: []}
        for n, w, value in _fields(entry):
            if n == 1 and w == 2:
                if code is not None:
                    raise ValueError("Duplicate DAT tag field")
                code = value.decode("ascii").lower()
            elif n == 3 and w == 0 and value:
                raise ValueError("Reverse-match DAT not supported")
            elif n == 2 and w == 2:
                fields = {(k, wt): v for k, wt, v in _fields(value)}
                ip = ipaddress.ip_address(fields[(1, 2)])
                net = ipaddress.ip_network((ip, fields[(2, 0)]), strict=True)
                ranges[net.version].append((int(net.network_address), int(net.broadcast_address)))
        if not code or code in tags or not any(ranges.values()):
            raise ValueError("Empty or duplicate DAT tag")
        tags[code] = {f: union(r) for f, r in ranges.items()}
    if not tags:
        raise ValueError("Empty DAT")
    return tags


def difference(left, right):
    """Return left minus right as exact disjoint ranges."""
    return union((a, b) for a, b, x, y in interval_segments(
        ((a, b, True) for a, b in left), ((a, b, True) for a, b in right))
        if x and not y)


def count(ranges):
    return sum(b - a + 1 for a, b in ranges)


def validate_diff(baseline, candidate, expected, approved):
    if baseline.keys() != candidate.keys():
        raise ValueError("DAT tags changed")
    if not set(expected).issubset(baseline):
        raise ValueError("Missing configured group")
    result = {}
    for tag in sorted(baseline):
        result[tag] = {}
        for f in (4, 6):
            old, new = baseline[tag][f], candidate[tag][f]
            if tag in expected and old != expected[tag][f]:
                raise ValueError(f"Baseline DAT differs from expected {tag} IPv{f}")
            removed, added = difference(old, new), difference(new, old)
            wanted = approved.get(tag, {}).get(f, [])
            if removed or added != wanted:
                raise ValueError(f"Unexpected DAT coverage change {tag} IPv{f}")
            if "private" in baseline and tag in expected:
                if count(difference(added, baseline["private"][f])) != count(added):
                    raise ValueError("Candidate overlaps PRIVATE")
            result[tag][str(f)] = {"baseline": str(count(old)), "added": str(count(added)),
                                   "removed": "0", "candidate": str(count(new))}
    return result


def write_build(base, snapshot, config, ranges, builder, filename):
    text = base / "generated/text"
    text.mkdir(parents=True)
    (base / "current").symlink_to(snapshot / "current", target_is_directory=True)
    report = {}
    for tag, families in ranges.items():
        cidrs = []
        for f, values in families.items():
            for a, b in values:
                cidrs.extend(str(n) for n in ipaddress.summarize_address_range(address(f, a), address(f, b)))
        if not cidrs:
            raise ValueError(f"Empty group {tag}")
        (text / (tag + ".txt")).write_text("\n".join(cidrs) + "\n", encoding="utf-8")
        report[tag] = {"cidr_count": len(cidrs)}
    report_path = base / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    config_path = base / "builder.json"
    output = base / filename
    config_path.write_text(json.dumps({"input": build_inputs(config, base),
        "output": [{"type": "v2rayGeoIPDat", "action": "output",
                    "args": {"outputDir": str(base), "outputName": filename}}]}), encoding="utf-8")
    subprocess.run([str(builder), "-c", str(config_path)], cwd=base, check=True, timeout=600)
    validate_build(output, config, report_path)
    return output


def snapshot_hashes(snapshot):
    paths = [f"current/data/GeoLite2-ASN-Blocks-IPv{f}.csv" for f in (4, 6)]
    paths += [f"current/country/GeoLite2-Country-Blocks-IPv{f}.csv" for f in (4, 6)]
    paths.append("current/country/GeoLite2-Country-Locations-en.csv")
    return {p: sha256(snapshot / p) for p in paths}


def run(snapshot, database, config, policy, bgp_dir, root, builder, allow_unverified,
        vrps=None, rpki_mode="off"):
    if rpki_mode not in ("off", "reject_invalid", "require_valid") or (rpki_mode != "off") != (vrps is not None):
        raise ValueError("Inconsistent RPKI policy")
    snapshot, root, builder = snapshot.resolve(), root.resolve(), builder.resolve()
    # Do not place an experimental artifact in the managed server/web trees.
    for forbidden in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if root == forbidden or forbidden in root.parents:
            raise ValueError("Use a separate private test directory")
    root = private_dir(root)
    if country_source(config) != "maxmind":
        raise ValueError("Candidate v1 requires MaxMind Country CSV")
    if not builder.is_file() or not os.access(builder, os.X_OK):
        raise ValueError("Missing executable GeoIP builder")
    configured = config.get("groups", {})
    if not isinstance(configured, dict) or not configured:
        raise ValueError("No explicitly configured groups")
    groups = {tag: group for tag, group in groups_from(config).items() if tag in configured}
    # Validate tags before using them as filenames.
    import re
    for tag in groups:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", tag) or re.fullmatch(r"[a-z]{2}", tag) or tag == "private":
            raise ValueError("Unsafe or reserved candidate group")
    classify = classifier(groups, policy)
    if shutil.disk_usage(root).free < 2 * 1024**3:
        raise ValueError("Require at least 2 GiB free for candidate staging")
    final = root / "candidate"
    fd = os.open(root / ".candidate.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if final.exists() or final.is_symlink():
            raise ValueError("Candidate bundle already exists; choose a fresh root")
        input_hashes = snapshot_hashes(snapshot)
        builder_hash = sha256(builder)
        baseline = {tag: {} for tag in groups}
        approved = {tag: {} for tag in groups}
        diagnostics = {}
        sources = {}
        rpki_stats = {}
        with ExitStack() as stack:
            db, sources["ipinfo"] = open_evidence(stack, database, "ipinfo-lite", True)
            for family in (4, 6):
                print(f"Selecting candidates IPv{family}", flush=True)
                left = sorted(maxmind(snapshot, family, "asn", identity), key=lambda r: (r[0], r[1]))
                if not left:
                    raise ValueError("Empty MaxMind ASN snapshot")
                old, candidates = baseline_and_candidates(left, ipinfo(db, family, "asn", identity), classify, groups)
                selected = candidates
                stats = {tag: Counter() for tag in groups}
                for a, b, (_, tag) in candidates:
                    stats[tag]["eligible"] += b - a + 1
                for source in ("caida-pfx2as", "ripe-ris"):
                    key = f"{source}-v{family}"
                    print(f"Checking full interval coverage: {key}", flush=True)
                    bdb, meta = open_evidence(stack, bgp_dir / (key + ".sqlite3"), source, not allow_unverified)
                    if bdb.execute("SELECT DISTINCT family FROM evidence").fetchall() != [(family,)]:
                        raise ValueError("Unexpected BGP address family")
                    sources[key] = meta
                    rpki_counts = Counter()
                    relevant = {label[0] for _, _, label in selected}
                    selected = list(confirm(selected, effective_routes(route_records(
                        bdb, family, vrps, rpki_mode, relevant, rpki_counts))))
                    if vrps is not None:
                        rpki_stats[key] = dict(rpki_counts)
                    for a, b, (_, tag) in selected:
                        stats[tag][source] += b - a + 1
                for tag in groups:
                    baseline[tag][family] = old[tag]
                    approved[tag][family] = union((a, b) for a, b, (_, t) in selected if t == tag)
                diagnostics[str(family)] = {tag: {k: str(c[k]) for k in ("eligible", "caida-pfx2as", "ripe-ris")}
                                            for tag, c in stats.items()}
        candidate = {t: {f: union(baseline[t][f] + approved[t][f]) for f in (4, 6)} for t in groups}
        with tempfile.TemporaryDirectory(prefix=".candidate-", dir=root) as temp:
            stage = Path(temp)
            print("Building private baseline DAT", flush=True)
            a = write_build(stage / "baseline", snapshot, config, baseline, builder, "geoip.dat")
            print("Building private candidate DAT", flush=True)
            b = write_build(stage / "trial", snapshot, config, candidate, builder, "geoip-candidate.dat")
            print("Validating exact binary coverage", flush=True)
            diff = validate_diff(read_dat(a), read_dat(b), baseline, approved)
            if snapshot_hashes(snapshot) != input_hashes or sha256(builder) != builder_hash:
                raise ValueError("Snapshot or builder changed during candidate build")
            bundle = stage / "bundle"
            bundle.mkdir(mode=0o700)
            for path, name in ((a, "geoip-baseline.dat"), (b, "geoip-candidate.dat")):
                os.replace(path, bundle / name)
                (bundle / name).chmod(0o600)
            report = {"schema_version": 1, "policy": "missing-maxmind-asn-dual-bgp-private",
                      "sources": sources, "selection": diagnostics, "coverage": diff,
                      "builder_sha256": builder_hash, "maxmind_files_sha256": input_hashes,
                      "organization_rules": policy, "groups": groups,
                      "baseline_sha256": sha256(bundle / "geoip-baseline.dat"),
                      "candidate_sha256": sha256(bundle / "geoip-candidate.dat")}
            if vrps is not None:
                report["rpki"] = {"mode": rpki_mode, "vrp_sha256": vrps.digest,
                                  "generated": vrps.generated, "route_counts": rpki_stats}
            (bundle / "candidate-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            (bundle / "candidate-report.json").chmod(0o600)
            os.rename(bundle, final)
    print(f"Private candidate ready: {final}", flush=True)


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("maxmind", "ipinfo", "config", "policy", "bgp-dir", "root"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--builder", type=Path, default=Path("/usr/local/bin/geoip"))
    parser.add_argument("--allow-unverified-bgp", action="store_true")
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        run(args.maxmind, args.ipinfo, config, policy, args.bgp_dir, args.root,
            args.builder, args.allow_unverified_bgp)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Candidate rejected: {exc}") from exc


if __name__ == "__main__":
    main()
