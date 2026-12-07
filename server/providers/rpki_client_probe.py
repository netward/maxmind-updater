#!/usr/bin/env python3
"""Read-only diagnostic of a native rpki-client JSON export; not a publication gate."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
import ijson
from ijson.common import JSONError, ObjectBuilder
from pathlib import Path
import stat

TALS = {"afrinic", "apnic", "arin", "lacnic", "ripe"}
LIMIT = 256 * 1024**2


class BoundedReader:
    def __init__(self, handle):
        self.handle = handle
        self.digest = hashlib.sha256()
        self.size = 0

    def read(self, size):
        if size < 0:
            raise ValueError("Unbounded read")
        chunk = self.handle.read(min(size, LIMIT + 1 - self.size))
        self.size += len(chunk)
        if self.size > LIMIT:
            raise ValueError("Oversized export")
        self.digest.update(chunk)
        return chunk


def collect_object(events, first, limit):
    builder = ObjectBuilder()
    builder.event(first[1], first[2])
    depth = 1
    for i, (_, event, value) in enumerate(events):
        if i >= limit:
            raise ValueError("Oversized JSON object")
        builder.event(event, value)
        if event in ("start_map", "start_array"):
            depth += 1
        elif event in ("end_map", "end_array"):
            depth -= 1
        if depth == 0:
            return builder.value
    raise ValueError("Incomplete JSON object")


def inspect(path, now=None, on_row=None):
    now = now or datetime.now(timezone.utc)
    families, anchors = Counter(), Counter()
    expired = count = 0
    meta = None
    seen = set()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= LIMIT:
            raise ValueError("Invalid export size or type")
        reader = BoundedReader(f)
        events = iter(ijson.parse(reader, use_float=True))
        if next(events, None) != ("", "start_map", None):
            raise ValueError("Expected top-level JSON object")
        for prefix, event, value in events:
            if prefix == "" and event == "map_key":
                if value in seen:
                    raise ValueError("Duplicate top-level field")
                seen.add(value)
            elif prefix == "metadata":
                if event != "start_map":
                    raise ValueError("Expected metadata object")
                meta = collect_object(events, (prefix, event, value), 20000)
            elif prefix == "roas":
                if event not in ("start_array", "end_array"):
                    raise ValueError("Expected roas array")
            elif prefix == "roas.item":
                if event != "start_map":
                    raise ValueError("Expected VRP object")
                row = collect_object(events, (prefix, event, value), 100)
                net = ipaddress.ip_network(row["prefix"], strict=True)
                asn, length, expires = row["asn"], row["maxLength"], row["expires"]
                if (type(asn) is not int or not 0 <= asn <= 4294967295
                        or type(length) is not int or not net.prefixlen <= length <= net.max_prefixlen
                        or type(expires) is not int or not 0 < expires <= 2**63 - 1):
                    raise ValueError("Malformed native VRP")
                ta = row["ta"]
                if ta not in TALS:
                    raise ValueError("Unexpected VRP TAL: " + str(ta))
                families[net.version] += 1
                anchors[ta] += 1
                expired += expires <= now.timestamp()
                count += 1
                if count > 3000000:
                    raise ValueError("Unexpected VRP count")
                if on_row is not None:
                    on_row(net, asn, length, ta, expires)
        after = os.fstat(f.fileno())
        if (reader.size != info.st_size or after.st_size != info.st_size
                or after.st_mtime_ns != info.st_mtime_ns
                or after.st_ctime_ns != info.st_ctime_ns):
            raise ValueError("Export changed while reading")
        digest = reader.digest.hexdigest()
    if meta is None or not count:
        raise ValueError("Missing metadata or VRPs")
    stamp = datetime.fromisoformat(meta["buildtime"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp > now:
        raise ValueError("Invalid buildtime")
    for key in ("tals", "invalidtals", "uniquevrps"):
        if type(meta[key]) is not int or meta[key] < 0:
            raise ValueError("Invalid metadata counter: " + key)
    files = meta["talfiles"]
    if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
        raise ValueError("Invalid TAL list")
    names = [Path(x).stem.lower() for x in files]
    checks = {
        "five_configured_tals": len(names) == 5 and set(names) == TALS,
        "five_valid_tals": meta["tals"] == 5 and meta["invalidtals"] == 0,
        "all_tals_have_vrps": set(anchors) == TALS,
        "both_families": set(families) == {4, 6},
        "count_matches": count == meta["uniquevrps"],
        "no_expired_vrps": expired == 0,
    }
    return {"diagnostic_only": True, "sha256": digest,
            "buildtime": stamp.isoformat(), "age_seconds": int((now-stamp).total_seconds()),
            "rows": count, "families": dict(families), "tal_counts": dict(anchors),
            "expired_rows": expired, "checks": checks,
            "metadata": {k: v for k, v in meta.items() if k != "buildmachine"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    try:
        report = inspect(args.export)
        print(json.dumps(report, indent=2, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, JSONError, OverflowError) as exc:
        parser.exit(2, f"Native export rejected: {exc}\n")
    return 0 if all(report["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
