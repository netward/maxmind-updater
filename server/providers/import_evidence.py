#!/usr/bin/env python3
"""Offline evidence importer. Never publishes a routing artifact."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from datetime import datetime, timezone

SOURCES = {
    "ipinfo-lite": ("https://ipinfo.io/developers/ipinfo-lite-database", "CC-BY-SA-4.0", "geolocation"),
    "dbip-country-lite": ("https://db-ip.com/db/download/ip-to-country-lite", "CC-BY-4.0", "geolocation"),
    "iptoasn": ("https://iptoasn.com/", "PDDL-1.0", "unspecified"),
    "ripe-ris": ("https://ris.ripe.net/docs/ris-whois/", "RIPE-NCC-terms", "bgp-origin"),
    "routeviews-rib": ("https://archive.routeviews.org/", "RouteViews-terms", "bgp-origin"),
    "caida-pfx2as": ("https://www.caida.org/catalog/datasets/routeviews-prefix2as/", "CAIDA-public-AUA", "bgp-origin"),
}
HEX = re.compile(r"[0-9a-f]{64}")
MAX_ROWS = 20_000_000


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bounds(first, last=None):
    if last is None:
        if "-" in first:
            first, last = first.split("-", 1)
        else:
            net = ipaddress.ip_network(first.strip(), strict=True)
            return net.version, net.network_address.packed, net.broadcast_address.packed, net.prefixlen
    a, b = ipaddress.ip_address(first.strip()), ipaddress.ip_address(last.strip())
    if a.version != b.version or int(a) > int(b):
        raise ValueError("Invalid address range")
    return a.version, a.packed, b.packed, None


def country(value):
    value = value.strip().upper()
    if value in ("", "-", "--", "ZZ"):
        return None
    if not re.fullmatch(r"[A-Z]{2}", value):
        raise ValueError("Invalid country code")
    return value


def asn(value):
    value = value.strip().upper()
    if value.startswith("AS"):
        value = value[2:]
    if value in ("", "-", "0"):
        return None
    if not re.fullmatch(r"[0-9]{1,10}", value) or not 1 <= int(value) <= 4294967295:
        raise ValueError("Invalid ASN")
    return int(value)


def origins(value):
    # Preserve ordering, MOAS boundaries and AS sets rather than pretending
    # every origin candidate is the unique owner of the prefix.
    groups = []
    for group in value.split("_"):
        if group.startswith("{") and group.endswith("}"):
            group = group[1:-1]
        if not re.fullmatch(r"[0-9]+(?:,[0-9]+)*", group):
            raise ValueError("Invalid CAIDA origin expression")
        values = [asn(token) for token in group.split(",")]
        if None in values:
            raise ValueError("Invalid CAIDA origin ASN")
        groups.append(values)
    return json.dumps(groups, separators=(",", ":"))


def rows(source, stream):
    if source == "ipinfo-lite":
        reader = csv.DictReader(stream)
        needed = {"network", "country_code", "asn", "as_name", "as_domain"}
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not needed.issubset(reader.fieldnames):
            raise ValueError("Unexpected IPinfo Lite CSV header")
        for row in reader:
            if None in row or any(row.get(k) is None for k in needed):
                raise ValueError("Invalid IPinfo row length")
            yield (*bounds(row["network"]), country(row["country_code"]), asn(row["asn"]),
                   row["as_name"] or None, row["as_domain"] or None, None)
    elif source == "ripe-ris":
        for line in stream:
            if not line.strip() or line.lstrip().startswith(("%", "#")):
                continue
            fields = line.split()
            if len(fields) != 3 or not fields[2].isdigit():
                raise ValueError("Unexpected RISwhois record")
            origin = re.sub(r"(?i)AS(?=\d)", "", fields[0])
            yield (*bounds(fields[1]), None, None, None, None, origins(origin))
    elif source == "routeviews-rib":
        # Deduplicated prefix + origin from bgpdump -m RIB records.
        # Multiple observations remain separate evidence rows.
        for line in stream:
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) != 2:
                raise ValueError("Expected RouteViews prefix/origin TSV")
            yield (*bounds(fields[0]), None, None, None, None, origins(fields[1]))
    else:
        reader = csv.reader(stream, delimiter="," if source == "dbip-country-lite" else "\t")
        for row in reader:
            if source == "dbip-country-lite" and len(row) == 3:
                yield (*bounds(row[0], row[1]), country(row[2]), None, None, None, None)
            elif source == "iptoasn" and len(row) == 5:
                yield (*bounds(row[0], row[1]), country(row[3]), asn(row[2]), row[4] or None, None, None)
            elif source == "caida-pfx2as" and len(row) == 3:
                yield (*bounds(f"{row[0]}/{row[1]}"), None, None, None, None, origins(row[2]))
            else:
                raise ValueError("Unexpected source row structure")


def import_source(source, input_path, output_path, expected=None, allow_unverified=False,
                  replace=False, max_rows=MAX_ROWS):
    if source not in SOURCES:
        raise ValueError("Unsupported source")
    input_path, output_path = Path(input_path), Path(output_path)
    if output_path.suffix != ".sqlite3" or output_path.resolve() == input_path.resolve():
        raise ValueError("Output must be a separate .sqlite3 file")
    if output_path.is_symlink() or (output_path.exists() and (not replace or not output_path.is_file())):
        raise ValueError("Output exists or is unsafe; use --replace for a regular database")
    if expected is not None and not HEX.fullmatch(expected):
        raise ValueError("Expected SHA256 must be 64 lowercase hex characters")
    if expected is None and not allow_unverified:
        raise ValueError("Supply an independently obtained SHA256 or explicitly allow an unverified local sample")
    digest = checksum(input_path)
    if expected is not None and digest != expected:
        raise ValueError("Input SHA256 mismatch")
    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, stage_name = tempfile.mkstemp(prefix=".provider-", suffix=".sqlite3", dir=output_path.parent)
    os.close(fd)
    stage = Path(stage_name)
    db = None
    try:
        db = sqlite3.connect(stage)
        db.executescript("""
            CREATE TABLE dataset (
                source TEXT NOT NULL, source_url TEXT NOT NULL, license TEXT NOT NULL,
                country_semantics TEXT NOT NULL, input_sha256 TEXT NOT NULL,
                checksum_matched INTEGER NOT NULL, imported_at TEXT NOT NULL,
                row_count INTEGER NOT NULL, schema_version INTEGER NOT NULL
            );
            CREATE TABLE evidence (
                family INTEGER NOT NULL, ip_start BLOB NOT NULL, ip_end BLOB NOT NULL,
                prefix_length INTEGER, country TEXT, asn INTEGER,
                as_name TEXT, as_domain TEXT, origin_groups TEXT
            );
        """)
        count = 0
        batch = []
        started = last_report = time.monotonic()
        print(f"Import {source}: reading records", flush=True)
        opener = gzip.open if input_path.name.endswith(".gz") else open
        with opener(input_path, "rt", encoding="utf-8-sig", newline="") as stream:
            for record in rows(source, stream):
                count += 1
                if count > max_rows:
                    raise ValueError("Source row limit exceeded")
                batch.append(record)
                if len(batch) == 10000:
                    db.executemany("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?,?)", batch)
                    batch.clear()
                    now = time.monotonic()
                    if now - last_report >= 5 or count % 250000 == 0:
                        print(f"Import {source}: {count:,} rows; {now - started:.1f}s elapsed", flush=True)
                        last_report = now
            if batch:
                db.executemany("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?,?)", batch)
        if count == 0:
            raise ValueError("Empty provider input")
        if checksum(input_path) != digest:
            raise ValueError("Input changed during import")
        url, license_name, semantics = SOURCES[source]
        db.execute("INSERT INTO dataset VALUES (?,?,?,?,?,?,?,?,?)", (
            source, url, license_name, semantics, digest, int(expected is not None),
            datetime.now(timezone.utc).isoformat(), count, 1))
        print(f"Import {source}: {count:,} rows read; building address index", flush=True)
        phase = "address index"
        last_report = time.monotonic()
        def report_sqlite():
            nonlocal last_report
            now = time.monotonic()
            if now - last_report >= 5:
                print(f"Import {source}: {phase}; {now - started:.1f}s elapsed", flush=True)
                last_report = now
            return 0
        db.set_progress_handler(report_sqlite, 100000)
        db.execute("CREATE INDEX evidence_start ON evidence(family, ip_start)")
        phase = "ASN index"
        print(f"Import {source}: building ASN index", flush=True)
        db.execute("CREATE INDEX evidence_asn ON evidence(asn)")
        phase = "commit"
        print(f"Import {source}: committing SQLite transaction", flush=True)
        db.commit()
        db.set_progress_handler(None, 0)
        db.close()
        db = None
        # A non-replace import must not clobber an output created concurrently.
        if replace:
            os.replace(stage, output_path)
        else:
            os.link(stage, output_path)
        print(f"Imported {source}: {count} rows; SHA256={digest}; private evidence only")
        return count
    finally:
        if db is not None:
            db.close()
        for path in (stage, Path(str(stage) + "-journal")):
            path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=tuple(SOURCES))
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--allow-unverified", action="store_true")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    try:
        import_source(args.source, args.input, args.output, args.expected_sha256,
                      args.allow_unverified, args.replace)
    except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
        raise SystemExit(f"Provider import rejected: {exc}") from exc


if __name__ == "__main__":
    main()
