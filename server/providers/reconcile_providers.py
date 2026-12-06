#!/usr/bin/env python3
"""Private shadow-mode reconciliation; no generation or publication."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from functools import lru_cache
import ipaddress
import json
from pathlib import Path
import sqlite3
import sys

from compare_providers import groups_from, matcher, maxmind, ipinfo, interval_segments

STATUSES = ("agreement", "conflict", "maxmind_only", "ipinfo_candidate", "unknown")


def decide(left, right):
    """Baseline-preserving policy, deliberately no automatic IPinfo promotion."""
    if left is None:
        return ("unknown" if right is None else "ipinfo_candidate"), None
    if right is None:
        return "maxmind_only", left
    return ("agreement" if left == right else "conflict"), left


def address(family, number):
    return (ipaddress.IPv4Address if family == 4 else ipaddress.IPv6Address)(number)


def range_info(family, start, end):
    return {"start": str(address(family, start)), "end": str(address(family, end)),
            "addresses": str(end - start + 1)}


def identity(name):
    return (name or "").strip()


def audit(left, right, family, field, match, tags, limit=10):
    counts = Counter()
    groups = {tag: Counter() for tag in (("RU",) if field == "country" else tags)}
    samples = defaultdict(list)
    group_samples = defaultdict(list)
    for start, end, x, y in interval_segments(left, right):
        size = end - start + 1
        if field == "asn":
            lx, nx = x if x is not None else (None, "")
            ly, ny = y if y is not None else (None, "")
            # An unknown ASN cannot justify promoting an organization.
            gx = match(nx) if lx is not None else frozenset()
            gy = match(ny) if ly is not None else frozenset()
        else:
            lx, ly = x, y
            gx = {"RU"} if x == "RU" else set()
            gy = {"RU"} if y == "RU" else set()
        status, baseline = decide(lx, ly)
        counts[status] += size
        if status != "agreement" and status != "unknown" and limit and len(samples[status]) < limit:
            sample = dict(range_info(family, start, end), maxmind=lx, ipinfo=ly,
                          baseline=baseline)
            if field == "asn":
                sample.update(maxmind_name=nx, ipinfo_name=ny)
            samples[status].append(sample)
        for tag in gx | gy:
            if tag in gx and tag in gy:
                key = "both"
            elif tag in gx:
                key = "maxmind_only"
            else:
                key = "ipinfo_only"
            groups[tag][key] += size
            if key != "both" and len(group_samples[(tag, key)]) < limit:
                sample = dict(range_info(family, start, end), maxmind=lx, ipinfo=ly,
                              reason=("same_asn_name_mismatch" if field == "asn" and
                                      lx is not None and lx == ly else status))
                if field == "asn":
                    sample.update(maxmind_name=nx, ipinfo_name=ny)
                group_samples[(tag,key)].append(sample)
    return {
        "address_counts": {k:str(counts[k]) for k in STATUSES},
        "samples": dict(samples),
        "groups": {tag: {**{k:str(c[k]) for k in ("both","maxmind_only","ipinfo_only")},
                         "samples": {k:group_samples[(tag,k)] for k in ("maxmind_only","ipinfo_only")}}
                   for tag,c in groups.items()}
    }


def open_evidence(stack, path, source, verified=False):
    db = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)))
    db.execute("BEGIN")
    meta = db.execute("SELECT source,input_sha256,checksum_matched FROM dataset").fetchall()
    if len(meta) != 1 or meta[0][0] != source or (verified and meta[0][2] != 1):
        raise ValueError(f"Unexpected evidence metadata for {source}")
    return db, {"source": meta[0][0], "input_sha256": meta[0][1],
                "checksum_matched": bool(meta[0][2])}


def bgp_lookup(db, family, ip):
    """Longest observed prefix for a SINGLE sample address, not the whole range."""
    addr = ipaddress.ip_address(ip)
    if addr.version != family:
        raise ValueError("Wrong BGP sample family")
    bits = addr.max_prefixlen
    n = int(addr)
    for length in range(bits, -1, -1):
        start = (n >> (bits - length)) << (bits - length)
        end = start + (1 << (bits - length)) - 1
        records = db.execute(
            "SELECT origin_groups FROM evidence WHERE family=? AND ip_start=? AND prefix_length=? AND ip_end=?",
            (family, address(family,start).packed, length,address(family,end).packed)).fetchall()
        if records:
            groups = sorted({tuple(group) for (raw,) in records for group in json.loads(raw)})
            return {"prefix":f"{address(family,start)}/{length}",
                    "origin_groups":[list(g) for g in groups]}
    return None


def run(base, database, config, bgp_paths=(), limit=10):
    if not 0 <= limit <= 100:
        raise ValueError("samples must be between 0 and 100")
    groups = groups_from(config)
    match = matcher(groups)
    result = {"schema_version":1,"policy":"maxmind-baseline-shadow",
              "groups":groups,"sample_limit_per_category":limit,"families":{},"sources":{}}
    with ExitStack() as stack:
        db, meta = open_evidence(stack,database,"ipinfo-lite",True)
        result["sources"]["ipinfo"] = meta
        bgp = {}
        for source,family,path in bgp_paths:
            key = f"{source}-v{family}"
            if key in bgp:
                raise ValueError("Duplicate BGP source/family")
            bdb,bmeta = open_evidence(stack,path,source)
            if bdb.execute("SELECT DISTINCT family FROM evidence").fetchall() != [(family,)]:
                raise ValueError("Unexpected BGP evidence family")
            bgp[key] = (family,bdb)
            result["sources"][key] = bmeta
        @lru_cache(maxsize=16384)
        def lookup(key, ip):
            family,bdb = bgp[key]
            return bgp_lookup(bdb,family,ip)
        for family in (4,6):
            output = {}
            for field in ("country","asn"):
                print(f"Reconciling IPv{family} {field}",file=sys.stderr,flush=True)
                left = sorted(maxmind(base,family,field,identity),key=lambda r:(r[0],r[1]))
                if not left:
                    raise ValueError("Empty MaxMind input")
                right = ipinfo(db,family,field,identity)
                report = audit(left,right,family,field,match,groups,limit)
                if field == "asn":
                    records = list(report["samples"].values())
                    records += [samples for g in report["groups"].values() for samples in g["samples"].values()]
                    for samples in records:
                        for sample in samples:
                            sample["bgp_at_start"] = {key:lookup(key,sample["start"])
                                for key,(fam,_) in bgp.items() if fam == family}
                output[field] = report
            result["families"][str(family)] = output
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maxmind",type=Path,required=True)
    parser.add_argument("--ipinfo",type=Path,required=True)
    parser.add_argument("--config",type=Path,required=True)
    parser.add_argument("--samples",type=int,default=10)
    parser.add_argument("--bgp",action="append",nargs=3,default=[],metavar=("SOURCE","FAMILY","FILE"))
    args = parser.parse_args()
    try:
        bgp = []
        for source,family,path in args.bgp:
            if source not in ("ripe-ris","caida-pfx2as","routeviews-rib") or family not in ("4","6"):
                raise ValueError("Invalid BGP source/family")
            bgp.append((source,int(family),Path(path)))
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        print(json.dumps(run(args.maxmind,args.ipinfo,config,bgp,args.samples),ensure_ascii=False,indent=2))
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error) as exc:
        raise SystemExit(f"Reconciliation rejected: {exc}") from exc


if __name__ == "__main__":
    main()
