#!/usr/bin/env python3
"""Private disk-backed origin-validation index for a Routinator /json export."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile

LIMIT = 256 * 1024**2
BATCH = 4096


class Reader:
    def __init__(self, handle):
        self.handle = handle
        self.sha = hashlib.sha256()
        self.size = 0

    def read(self, size):
        if size < 0:
            raise ValueError("Unbounded read")
        chunk = self.handle.read(min(size, LIMIT + 1 - self.size))
        self.size += len(chunk)
        if self.size > LIMIT:
            raise ValueError("Oversized VRP export")
        self.sha.update(chunk)
        return chunk


def object_from(events, limit):
    # Only flat native VRP objects and small metadata maps are required.
    result = {}
    for i, (_, event, value) in enumerate(events):
        if i >= limit:
            raise ValueError("Oversized JSON object")
        if event == "end_map":
            return result
        if event != "map_key" or value in result:
            raise ValueError("Malformed or duplicate JSON field")
        item = next(events, None)
        if item is None or item[1] not in ("string", "number", "null", "boolean"):
            raise ValueError("Expected scalar JSON field")
        result[value] = item[2]
    raise ValueError("Truncated JSON object")


def scan(path, max_age_hours=24, now=None, on_row=None):
    """Stream native /json and hash exactly the bytes consumed."""
    import ijson
    from ijson.common import JSONError
    now = now or datetime.now(timezone.utc)
    counts = Counter({4: 0, 6: 0})
    metadata = None
    seen = set()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= LIMIT:
            raise ValueError("Missing or unsafe VRP export")
        reader = Reader(handle)
        try:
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
                    metadata = object_from(events, 1000)
                elif prefix == "roas":
                    if event not in ("start_array", "end_array"):
                        raise ValueError("Expected VRP array")
                elif prefix == "roas.item":
                    if event != "start_map":
                        raise ValueError("Expected VRP object")
                    row = object_from(events, 100)
                    net = ipaddress.ip_network(row["prefix"], strict=True)
                    asn, maximum = row["asn"], row["maxLength"]
                    if isinstance(asn, str) and re.fullmatch(r"AS[0-9]{1,10}", asn):
                        asn = int(asn[2:])
                    if (type(asn) is not int or not 0 <= asn <= 4294967295
                            or type(maximum) is not int
                            or not net.prefixlen <= maximum <= net.max_prefixlen):
                        raise ValueError("Malformed VRP")
                    counts[net.version] += 1
                    if counts[4] + counts[6] > 3000000:
                        raise ValueError("Unexpected global VRP count")
                    if on_row is not None:
                        on_row(net, asn, maximum)
        except (JSONError, OverflowError) as exc:
            raise ValueError("Malformed VRP JSON") from exc
        after = os.fstat(handle.fileno())
        if (reader.size != before.st_size or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns
                or after.st_ctime_ns != before.st_ctime_ns):
            raise ValueError("VRP export changed during read")
        digest = reader.sha.hexdigest()
    if metadata is None or not all(counts.values()) or sum(counts.values()) < 10000:
        raise ValueError("Missing metadata or incomplete global VRPs")
    generated = metadata["generated"]
    if type(generated) is not int or not 0 <= now.timestamp() - generated <= max_age_hours * 3600:
        raise ValueError("Stale or future VRP export")
    return {"generated": generated, "sha256": digest, "row_counts": dict(counts)}


def semantic_digest(db):
    h = hashlib.sha256(b"mmu-effective-vrp-v1\n")
    for f, length, network, asn, maximum in db.execute(
            "SELECT family,length,network,asn,max_length FROM vrp "
            "ORDER BY family,length,network,asn"):
        h.update(f"{f}:{length}:{int.from_bytes(network, 'big')}:{asn}:{maximum}\n".encode("ascii"))
    return h.hexdigest()


def build(path, destination, max_age_hours=24, now=None):
    """Import after validator shutdown, publishing a new private index only."""
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    fd, filename = tempfile.mkstemp(prefix=".vrp-index-", dir=destination.parent)
    os.close(fd)
    stage = Path(filename)
    try:
        db = sqlite3.connect(stage)
        try:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA cache_size=-8192")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("""CREATE TABLE vrp(
                family INTEGER NOT NULL, length INTEGER NOT NULL,
                network BLOB NOT NULL, asn INTEGER NOT NULL,
                max_length INTEGER NOT NULL,
                PRIMARY KEY(family,length,network,asn)
            ) WITHOUT ROWID""")
            db.execute("CREATE TABLE metadata (record TEXT NOT NULL)")
            batch = []

            def flush():
                db.executemany("INSERT INTO vrp VALUES (?,?,?,?,?) ON CONFLICT "
                               "DO UPDATE SET max_length=max(max_length,excluded.max_length)", batch)
                batch.clear()

            def add(net, asn, maximum):
                batch.append((net.version, net.prefixlen, net.network_address.packed, asn, maximum))
                if len(batch) >= BATCH:
                    flush()

            report = scan(path, max_age_hours, now, add)
            flush()
            report["schema_version"] = 1
            report["effective_sha256"] = semantic_digest(db)
            db.execute("INSERT INTO metadata VALUES (?)", (json.dumps(report, sort_keys=True),))
            db.commit()
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("VRP index integrity failure")
        finally:
            db.close()
        with stage.open("rb") as handle:
            os.fsync(handle.fileno())
        os.link(stage, destination)
        return report
    finally:
        stage.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            Path(str(stage) + suffix).unlink(missing_ok=True)


class DiskVRPs:
    """Origin lookup interface compatible with the existing in-memory VRPs."""
    def __init__(self, path):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unsafe VRP index")
        self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            self.db.execute("PRAGMA query_only=ON")
            self.db.execute("PRAGMA cache_size=-8192")
            report = json.loads(self.db.execute("SELECT record FROM metadata").fetchone()[0])
            if report["schema_version"] != 1:
                raise ValueError("Invalid VRP index schema")
            self.digest = report["sha256"]
            self.generated = report["generated"]
            self.row_counts = {int(k): v for k, v in report["row_counts"].items()}
            self.effective_sha256 = report["effective_sha256"]
            self.lengths = {family: [r[0] for r in self.db.execute(
                "SELECT DISTINCT length FROM vrp WHERE family=?", (family,))]
                for family in (4, 6)}
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def validate(self, family, start, length, asn):
        bits = {4: 32, 6: 128}[family]
        if (type(length) is not int or not 0 <= length <= bits
                or type(start) is not int or not 0 <= start < (1 << bits)
                or start % (1 << (bits - length))
                or type(asn) is not int or not 1 <= asn <= 4294967295):
            raise ValueError("Malformed route for origin validation")
        covered = False
        for size in self.lengths[family]:
            if size > length:
                continue
            network = ((start >> (bits-size)) << (bits-size)).to_bytes(bits//8, "big")
            row = self.db.execute(
                "SELECT max_length FROM vrp WHERE family=? AND length=? AND network=? AND asn=?",
                (family, size, network, asn)).fetchone()
            if row is not None:
                if row[0] >= length:
                    return "valid"
                covered = True
            elif not covered:
                covered = self.db.execute(
                    "SELECT 1 FROM vrp WHERE family=? AND length=? AND network=? LIMIT 1",
                    (family, size, network)).fetchone() is not None
        return "invalid" if covered else "notfound"
