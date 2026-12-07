#!/usr/bin/env python3
"""Authenticated provider acquisition. Private evidence, never routing publication."""
from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote

from import_evidence import import_source, checksum, HEX, asn, country

IPINFO = "https://ipinfo.io/data/ipinfo_lite.csv.gz"
TWOIP = "https://api.2ip.io"
MAX_DOWNLOAD = 256 * 1024**2
MAX_JSON = 8 * 1024**2
MIN_FREE = 2 * 1024**3


class ProviderError(ValueError):
    pass


class ProviderUnavailable(ProviderError):
    """Transient provider transport failure; never a local integrity failure."""


TRANSIENT_CURL = frozenset((5, 6, 7, 18, 28, 52, 55, 56))


def fetch(url, token_name, destination, limit, follow=False):
    """Keep token out of argv, subprocess environment, and error messages."""
    token = os.environ.get(token_name, "")
    if not token or len(token) > 1024 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ProviderError(f"Missing or invalid {token_name}")
    # URLs are constructed only from fixed provider hosts and validated inputs.
    config = f'url = "{url}?token={quote(token, safe="")}"\n'
    cmd = ["curl", "--disable", "--config", "-", "--silent", "--fail",
           "--proto", "=https", "--proto-redir", "=https",
           "--connect-timeout", "15", "--max-time", "300" if follow else "30",
           "--max-filesize", str(limit), "--output", str(destination),
           "--write-out", "%{http_code}"]
    if follow:
        cmd += ["--location", "--max-redirs", "5"]
    # Report only file size, never curl URLs or raw error bodies.
    stop = threading.Event()
    started = time.monotonic()
    def report_download():
        while not stop.wait(5):
            try:
                size = destination.stat().st_size
            except FileNotFoundError:
                size = 0
            print(f"IPinfo download: {size / 1024**2:.1f} MiB received; "
                  f"{time.monotonic() - started:.0f}s elapsed", flush=True)
    reporter = None
    if url == IPINFO:
        reporter = threading.Thread(target=report_download, daemon=True)
        reporter.start()
    # No automatic retry: quota-consuming lookups must be explicit.
    try:
        result = subprocess.run(cmd, input=config.encode(), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=False,
                                env={k: v for k, v in os.environ.items()
                                     if k not in ("IPINFO_TOKEN", "TWOIP_TOKEN",
                                                  "MAXMIND_LICENSE_KEY", "MAXMIND_ACCOUNT_ID")},
                                timeout=310 if follow else 40)
    except InterruptedError:
        raise
    except subprocess.TimeoutExpired:
        raise ProviderUnavailable("Provider request could not complete") from None
    except OSError:
        raise ProviderError("Provider request could not complete") from None
    finally:
        stop.set()
        if reporter is not None:
            reporter.join()
    status = result.stdout.decode("ascii", errors="ignore")
    if result.returncode or status != "200":
        status = status if re.fullmatch(r"[0-9]{3}", status) else "unknown"
        transient = (result.returncode in TRANSIENT_CURL or
                     (result.returncode == 22 and (status == "429" or status.startswith("5"))))
        error = ProviderUnavailable if transient else ProviderError
        raise error(f"Provider request failed: HTTP {status}, curl exit {result.returncode}")
    if not destination.is_file() or not 0 < destination.stat().st_size <= limit:
        raise ProviderError("Invalid provider response size")


def parse_json(path):
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ProviderError("Duplicate JSON key")
            obj[key] = value
        return obj
    try:
        if path.stat().st_size > MAX_JSON:
            raise ProviderError("Oversized JSON response")
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    except (UnicodeError, json.JSONDecodeError):
        raise ProviderError("Invalid provider JSON") from None
    if not isinstance(value, dict):
        raise ProviderError("Expected JSON object")
    return value


def private_dir(path):
    path = Path(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ProviderError("Use a private directory owned by the current user (mode 0700)")
    return path


def ipinfo_checksum(stage):
    path = stage / "checksums.json"
    fetch(IPINFO + "/checksums", "IPINFO_TOKEN", path, 65536, follow=True)
    checksums = parse_json(path).get("checksums")
    digest = checksums.get("sha256") if isinstance(checksums, dict) else None
    if not isinstance(digest, str) or not HEX.fullmatch(digest):
        raise ProviderError("Missing or invalid IPinfo SHA256")
    return digest


def code_fingerprint():
    base = Path(__file__).resolve().parent
    return {name: checksum(base / name) for name in ("fetch_providers.py", "import_evidence.py")}


def sync_ipinfo(root, check_only=False):
    root = private_dir(root)
    lock = root / ".ipinfo.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix=".ipinfo-", dir=root) as temp:
            stage = Path(temp)
            print("IPinfo: fetching source checksum", flush=True)
            digest = ipinfo_checksum(stage)
            if check_only:
                print(f"IPinfo checksum access OK: {digest}")
                return "checked"
            output = root / "ipinfo.sqlite3"
            state = root / "ipinfo-state.json"
            if output.is_symlink() or state.is_symlink():
                raise ProviderError("Unsafe IPinfo output path")
            print("IPinfo: checking local cache", flush=True)
            code = code_fingerprint()
            try:
                record = parse_json(state)
                if (record.get("schema_version") == 1 and record.get("source_sha256") == digest
                        and record.get("code") == code and output.is_file()
                        and record.get("database_sha256") == checksum(output)):
                    print("IPinfo unchanged; skipping database download and import")
                    return "unchanged"
            except InterruptedError:
                raise
            except (OSError, ValueError):
                pass
            if shutil.disk_usage(root).free < MIN_FREE + MAX_DOWNLOAD:
                raise ProviderError("Insufficient disk space for IPinfo staging (minimum 2 GiB plus download budget)")
            archive = stage / "ipinfo_lite.csv.gz"
            print("IPinfo: downloading database", flush=True)
            started = time.monotonic()
            fetch(IPINFO, "IPINFO_TOKEN", archive, MAX_DOWNLOAD, follow=True)
            print(f"IPinfo: downloaded {archive.stat().st_size / 1024**2:.1f} MiB "
                  f"in {time.monotonic() - started:.1f}s; verifying SHA256", flush=True)
            if checksum(archive) != digest:
                raise ProviderError("IPinfo download SHA256 mismatch; retry later")
            # Build an isolated database, then publish private output. A failed
            # fetch or import never replaces a previously usable database.
            staged_db = stage / "ipinfo.sqlite3"
            print("IPinfo: importing verified CSV into SQLite", flush=True)
            started = time.monotonic()
            count = import_source("ipinfo-lite", archive, staged_db, expected=digest)
            print(f"IPinfo: import completed in {time.monotonic() - started:.1f}s; hashing database", flush=True)
            record = {"schema_version": 1, "source_sha256": digest,
                      "database_sha256": checksum(staged_db), "code": code, "rows": count}
            metadata = stage / "state.json"
            metadata.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
            metadata.chmod(0o600)
            print("IPinfo: committing private database and cache metadata", flush=True)
            os.replace(staged_db, output)
            os.replace(metadata, state)
            print(f"IPinfo updated: {count} rows")
            return "updated"


def normalize_twoip(kind, target, payload):
    if kind == "ip":
        requested = ipaddress.ip_address(target)
        if ipaddress.ip_address(payload["ip"]) != requested:
            raise ProviderError("2IP returned a different IP")
        obj = payload.get("asn")
        if not isinstance(obj, dict):
            raise ProviderError("Missing 2IP ASN object")
        number = asn(str(obj["id"]))
        return {"source": "2ip", "ip": str(requested),
                "country_code": country(payload["code"]), "asn": number}
    number = asn(target)
    if number is None or asn(str(payload["id"])) != number:
        raise ProviderError("2IP returned a different ASN")
    prefixes = payload.get("prefixes")
    if not isinstance(prefixes, list) or not prefixes or len(prefixes) > 200000:
        raise ProviderError("Missing or invalid 2IP prefixes")
    networks = {ipaddress.ip_network(p, strict=True) for p in prefixes}
    return {"source": "2ip", "asn": number,
            "ipv4_prefixes": sum(p.version == 4 for p in networks),
            "ipv6_prefixes": sum(p.version == 6 for p in networks)}


def lookup_twoip(kind, target, root):
    root = private_dir(root)
    if kind == "ip":
        addr = ipaddress.ip_address(target)
        if not addr.is_global:
            raise ProviderError("Only public IP addresses can be queried")
        path = "/" + quote(str(addr), safe=":")
    else:
        number = asn(target)
        if number is None:
            raise ProviderError("Expected positive ASN")
        path = "/asn/" + str(number)
    with tempfile.TemporaryDirectory(prefix=".twoip-", dir=root) as temp:
        dest = Path(temp) / "response.json"
        fetch(TWOIP + path, "TWOIP_TOKEN", dest, MAX_JSON)
        try:
            result = normalize_twoip(kind, target, parse_json(dest))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderError("Invalid 2IP response or mismatched target") from None
    print(json.dumps(result, ensure_ascii=False))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="private provider work directory")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("ipinfo-check")
    sub.add_parser("ipinfo-sync")
    sub.add_parser("twoip-ip").add_argument("target")
    sub.add_parser("twoip-asn").add_argument("target")
    args = parser.parse_args()
    try:
        if args.action.startswith("ipinfo"):
            sync_ipinfo(args.root, args.action == "ipinfo-check")
        else:
            lookup_twoip("ip" if args.action == "twoip-ip" else "asn", args.target, args.root)
    except BlockingIOError:
        raise SystemExit("Another IPinfo sync is running") from None
    except ProviderError as exc:
        raise SystemExit(f"Provider rejected: {exc}") from None
    except Exception:
        # Do not echo raw upstream bodies or exception strings containing URLs.
        raise SystemExit("Provider operation failed; check input format, disk space and permissions") from None


if __name__ == "__main__":
    main()
