#!/usr/bin/env python3
"""Acquire or normalize BGP snapshots for private, explicit evidence imports."""
from __future__ import annotations

from contextlib import closing
import argparse
import ipaddress
import re
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlsplit
import os

from import_evidence import import_source, origins, checksum
import shutil
import hashlib
from fetch_providers import private_dir

LIMIT = 128 * 1024**2
RIS = "https://www.ris.ripe.net/dumps/riswhoisdump.IPv{family}.gz"


def caida_url(url, family):
    parsed = urlsplit(url)
    folder = "routeviews-prefix2as" if family == 4 else "routeviews6-prefix2as"
    pattern = rf"/datasets/routing/{folder}/\d{{4}}/\d{{2}}/routeviews-rv[26]-\d{{8}}-\d{{4}}\.pfx2as\.gz"
    if (parsed.scheme != "https" or parsed.netloc not in
            ("publicdata.caida.org", "data.caida.org") or parsed.query or parsed.fragment
            or not re.fullmatch(pattern, parsed.path)):
        raise ValueError("Expected a dated official CAIDA pfx2as HTTPS URL")
    return url


def download(url, destination):
    subprocess.run(["curl", "--disable", "--fail", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https", "--location",
                    "--max-redirs", "3", "--connect-timeout", "15", "--max-time", "300",
                    "--max-filesize", str(LIMIT), "--output", str(destination), url], check=True,
                   env={k: v for k, v in os.environ.items() if k not in
                        ("IPINFO_TOKEN", "TWOIP_TOKEN", "MAXMIND_LICENSE_KEY", "MAXMIND_ACCOUNT_ID")})
    if not 0 < destination.stat().st_size <= LIMIT:
        raise ValueError("Invalid BGP download size")


def importer_fingerprint():
    base = Path(__file__).resolve().parent
    return hashlib.sha256((checksum(base / "fetch_bgp.py") +
                           checksum(base / "import_evidence.py")).encode()).hexdigest()


def sync(root, source, family, url=None, expected=None, allow_unverified=False,
         previous=None, previous_meta=None):
    if expected is None and not allow_unverified:
        raise ValueError("Supply provider SHA256 or explicitly allow HTTPS-only evidence")
    root = private_dir(root)
    if source == "ripe-ris":
        if url is not None:
            raise ValueError("RIS uses its fixed official URL")
        url = RIS.format(family=family)
    else:
        url = caida_url(url or "", family)
    out = root / f"{source}-v{family}.sqlite3"
    with tempfile.TemporaryDirectory(prefix=".bgp-", dir=root) as temp:
        path = Path(temp) / "snapshot.gz"
        print(f"Downloading {source} IPv{family}", flush=True)
        download(url, path)
        digest = checksum(path)
        if expected is not None and digest != expected:
            raise ValueError("BGP input SHA256 mismatch")
        if (previous is not None and previous_meta is not None
                and previous_meta.get("source") == source
                and previous_meta.get("family") == family
                and previous_meta.get("input_sha256") == digest
                and previous_meta.get("importer_sha256") == importer_fingerprint()
                and previous_meta.get("checksum_matched") == (expected is not None)
                and not previous.is_symlink() and previous.is_file()
                and checksum(previous) == previous_meta.get("database_sha256")):
            if out.is_symlink() or (out.exists() and not out.is_file()):
                raise ValueError("Unsafe output")
            stage = Path(temp) / "cached.sqlite3"
            shutil.copy2(previous, stage)
            os.replace(stage, out)
            print(f"BGP unchanged; skipping import: {source} IPv{family}", flush=True)
            return
        # Import to a separate database and check family before replacing.
        stage = Path(temp) / "evidence.sqlite3"
        import_source(source, path, stage, expected=expected, allow_unverified=allow_unverified)
        import sqlite3
        with closing(sqlite3.connect(stage)) as db, db:
            if db.execute("SELECT DISTINCT family FROM evidence").fetchall() != [(family,)]:
                raise ValueError("Unexpected BGP address family")
        if out.is_symlink() or (out.exists() and not out.is_file()):
            raise ValueError("Unsafe output")
        os.replace(stage, out)
    print(f"BGP evidence ready: {out}")


def rib_origin(line):
    fields = line.rstrip("\r\n").split("|")
    if len(fields) < 8 or fields[0] not in ("TABLE_DUMP2", "TABLE_DUMP") or fields[2] != "B":
        raise ValueError("Expected bgpdump -m RIB record, not updates")
    prefix = ipaddress.ip_network(fields[5], strict=True)
    path = fields[6].split()
    if not path:
        return None
    last = path[-1]
    # Confederations and unsupported encodings are rejected, not guessed.
    origins(last)
    return f"{prefix}\t{last}\n"


def normalize_rib(input_path, output_path):
    """Use a disk-backed unique table to deduplicate peer observations."""
    import sqlite3
    if output_path.exists() or output_path.is_symlink():
        raise ValueError("Output already exists")
    with tempfile.TemporaryDirectory(prefix=".rib-", dir=output_path.parent) as temp:
        dbpath = Path(temp) / "unique.sqlite3"
        stage = Path(temp) / "prefixes.tsv"
        with closing(sqlite3.connect(dbpath)) as db, db:
            db.execute("CREATE TABLE routes (record TEXT PRIMARY KEY) WITHOUT ROWID")
            batch = []
            with input_path.open(encoding="utf-8") as stream:
                for line in stream:
                    row = rib_origin(line)
                    if row is not None:
                        batch.append((row,))
                    if len(batch) >= 10000:
                        db.executemany("INSERT OR IGNORE INTO routes VALUES (?)", batch)
                        batch.clear()
                db.executemany("INSERT OR IGNORE INTO routes VALUES (?)", batch)
            with stage.open("w", encoding="utf-8") as out:
                for (line,) in db.execute("SELECT record FROM routes ORDER BY record"):
                    out.write(line)
        if not stage.stat().st_size:
            raise ValueError("Empty RIB result")
        stage.chmod(0o600)
        os.link(stage, output_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("sync")
    p.add_argument("source", choices=("ripe-ris", "caida-pfx2as"))
    p.add_argument("family", type=int, choices=(4, 6))
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--url")
    p.add_argument("--expected-sha256")
    p.add_argument("--allow-unverified", action="store_true")
    p = sub.add_parser("normalize-rib")
    p.add_argument("input", type=Path)
    p.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "sync":
            sync(args.root, args.source, args.family, args.url,
                 args.expected_sha256, args.allow_unverified)
        else:
            normalize_rib(args.input, args.output)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"BGP operation rejected: {exc}") from exc


if __name__ == "__main__":
    main()
