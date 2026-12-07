#!/usr/bin/env python3
"""Read-only diagnostic of a native rpki-client JSON export; not a publication gate."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import stat

TALS = {"afrinic", "apnic", "arin", "lacnic", "ripe"}
LIMIT = 256 * 1024**2


def inspect(path, now=None):
    now = now or datetime.now(timezone.utc)
    with path.open("rb") as f:
        info = __import__("os").fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= LIMIT:
            raise ValueError("Invalid export size or type")
        raw = f.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Oversized export")
    digest = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    del raw
    meta = data["metadata"]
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
    rows = data["roas"]
    if not isinstance(rows, list) or not 0 < len(rows) <= 3000000:
        raise ValueError("Unexpected VRP array")
    families, anchors = Counter(), Counter()
    expired = 0
    for row in rows:
        net = ipaddress.ip_network(row["prefix"], strict=True)
        asn, length, expires = row["asn"], row["maxLength"], row["expires"]
        if (type(asn) is not int or not 0 <= asn <= 4294967295
                or type(length) is not int or not net.prefixlen <= length <= net.max_prefixlen
                or type(expires) is not int):
            raise ValueError("Malformed native VRP")
        ta = row["ta"]
        if ta not in TALS:
            raise ValueError("Unexpected VRP TAL: " + str(ta))
        families[net.version] += 1
        anchors[ta] += 1
        expired += expires <= now.timestamp()
    checks = {
        "five_configured_tals": len(names) == 5 and set(names) == TALS,
        "five_valid_tals": meta["tals"] == 5 and meta["invalidtals"] == 0,
        "all_tals_have_vrps": set(anchors) == TALS,
        "both_families": set(families) == {4, 6},
        "count_matches": len(rows) == meta["uniquevrps"],
        "no_expired_vrps": expired == 0,
    }
    return {"diagnostic_only": True, "sha256": digest,
            "buildtime": stamp.isoformat(), "age_seconds": int((now-stamp).total_seconds()),
            "rows": len(rows), "families": dict(families), "tal_counts": dict(anchors),
            "expired_rows": expired, "checks": checks,
            "metadata": {k: v for k, v in meta.items() if k != "buildmachine"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    try:
        report = inspect(args.export)
        print(json.dumps(report, indent=2, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(2, f"Native export rejected: {exc}\n")
    return 0 if all(report["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
