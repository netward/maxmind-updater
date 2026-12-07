#!/usr/bin/env python3
"""Experimental private VRP index. Not connected to publication or activation."""
import argparse
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from rpki_client_probe import inspect, JSONError


def build(source, destination, now=None):
    """Build an immutable index; do not overwrite an existing destination."""
    now = now or datetime.now(timezone.utc)
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    fd, filename = tempfile.mkstemp(prefix=".vrps-", dir=destination.parent)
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
                max_length INTEGER NOT NULL, ta TEXT NOT NULL,
                expires INTEGER NOT NULL,
                PRIMARY KEY(family,length,network,asn,max_length,ta)
            ) WITHOUT ROWID""")
            db.execute("CREATE TABLE metadata (report TEXT NOT NULL)")
            batch = []
            earliest = None

            def flush():
                db.executemany("INSERT INTO vrp VALUES (?,?,?,?,?,?,?)", batch)
                batch.clear()

            def add(net, asn, max_length, ta, expires):
                nonlocal earliest
                earliest = expires if earliest is None else min(earliest, expires)
                batch.append((net.version, net.prefixlen, net.network_address.packed,
                              asn, max_length, ta, expires))
                if len(batch) >= 4096:
                    flush()

            report = inspect(source, now, on_row=add)
            flush()
            if not all(report["checks"].values()):
                raise ValueError("Native export failed diagnostic checks")
            if report["age_seconds"] > 86400:
                raise ValueError("Stale export")
            report["valid_until"] = min(earliest, int(datetime.fromisoformat(
                report["buildtime"]).timestamp()) + 86400)
            report["index_schema_version"] = 1
            if report["valid_until"] <= now.timestamp():
                raise ValueError("Index already expired")
            db.execute("INSERT INTO metadata VALUES (?)", (json.dumps(report, sort_keys=True),))
            if db.execute("SELECT COUNT(*) FROM vrp").fetchone()[0] != report["rows"]:
                raise ValueError("Index row count mismatch")
            db.commit()
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Index integrity failure")
        finally:
            db.close()
        with stage.open("rb") as handle:
            os.fsync(handle.fileno())
        # Hard link is an atomic no-clobber publication on the same filesystem.
        os.link(stage, destination)
        dirfd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return report
    finally:
        stage.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            Path(str(stage) + suffix).unlink(missing_ok=True)


class Index:
    def __init__(self, path):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unsafe index file")
        self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            self.db.execute("PRAGMA cache_size=-8192")
            self.report = json.loads(self.db.execute("SELECT report FROM metadata").fetchone()[0])
            if self.report["index_schema_version"] != 1:
                raise ValueError("Unknown index schema")
            self.lengths = {family: [row[0] for row in self.db.execute(
                "SELECT DISTINCT length FROM vrp WHERE family=?", (family,))]
                for family in (4, 6)}
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def validate(self, family, start, length, asn, now=None):
        now = now or datetime.now(timezone.utc)
        if not datetime.fromisoformat(self.report["buildtime"]) <= now or now.timestamp() >= self.report["valid_until"]:
            raise ValueError("Index is stale or in future")
        bits = {4: 32, 6: 128}[family]
        if (type(length) is not int or not 0 <= length <= bits
                or type(start) is not int or not 0 <= start < (1 << bits)
                or start % (1 << (bits - length))
                or type(asn) is not int or not 1 <= asn <= 4294967295):
            raise ValueError("Malformed route")
        covered = False
        for size in self.lengths[family]:
            if size > length:
                continue
            network = ((start >> (bits-size)) << (bits-size)).to_bytes(bits//8, "big")
            count, valid = self.db.execute(
                "SELECT COUNT(*), MAX(CASE WHEN asn=? AND max_length>=? THEN 1 ELSE 0 END) "
                "FROM vrp WHERE family=? AND length=? AND network=?",
                (asn, length, family, size, network)).fetchone()
            if valid:
                return "valid"
            covered |= bool(count)
        return "invalid" if covered else "notfound"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("index", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.export, args.index), indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, JSONError, OverflowError) as exc:
        parser.exit(2, f"Index build rejected: {exc}\n")


if __name__ == "__main__":
    main()
