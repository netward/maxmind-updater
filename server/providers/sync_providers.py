#!/usr/bin/env python3
"""Refresh a complete private evidence generation; never publish routing files."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from contextlib import closing, contextmanager, nullcontext

import yaml
import fetch_bgp
from fetch_providers import private_dir, sync_ipinfo
from import_evidence import checksum

CAIDA = "https://publicdata.caida.org/datasets/routing/"
FOLDERS = {4: "routeviews-prefix2as", 6: "routeviews6-prefix2as"}
COLLECTORS = {4: "rv2", 6: "rv6"}
FILES = {"ipinfo.sqlite3": ("ipinfo-lite", None)}
FILES.update({f"{s}-v{f}.sqlite3": (s, f)
              for s in ("caida-pfx2as", "ripe-ris") for f in (4, 6)})
GENERATION = re.compile(r"generation-[0-9a-f]{32}")
HEX = re.compile(r"[0-9a-f]{64}")
MIN_FREE = 4 * 1024**3
LOCK = Path("/run/lock/maxmind-updater.lock")


def settings(config):
    value = config.get("provider_sync", {})
    if not isinstance(value, dict) or set(value) - {
            "enabled", "allow_unverified_bgp", "caida_max_age_days"}:
        raise ValueError("Invalid provider_sync options")
    for key in ("enabled", "allow_unverified_bgp"):
        if type(value.get(key, False)) is not bool:
            raise ValueError(f"provider_sync.{key} must be boolean")
    age = value.get("caida_max_age_days", 7)
    if type(age) is not int or not 1 <= age <= 28:
        raise ValueError("caida_max_age_days must be an integer from 1 to 28")
    return value.get("enabled", False), value.get("allow_unverified_bgp", False), age


def maintenance_settings(config):
    value = config.get("provider_maintenance", {})
    if not isinstance(value, dict) or set(value) - {
            "max_checked_age_hours", "retention_enabled", "keep_last",
            "min_age_hours", "candidate_cache"}:
        raise ValueError("Invalid provider_maintenance options")
    for key in ("retention_enabled", "candidate_cache"):
        if type(value.get(key, False if key == "retention_enabled" else True)) is not bool:
            raise ValueError(f"provider_maintenance.{key} must be boolean")
    for key, default, low, high in (
            ("max_checked_age_hours", 36, 1, 168),
            ("keep_last", 3, 2, 30), ("min_age_hours", 48, 48, 720)):
        n = value.get(key, default)
        if type(n) is not int or not low <= n <= high:
            raise ValueError(f"Invalid provider_maintenance.{key}")
    return {"max_checked_age_hours": value.get("max_checked_age_hours", 36),
            "retention_enabled": value.get("retention_enabled", False),
            "keep_last": value.get("keep_last", 3),
            "min_age_hours": value.get("min_age_hours", 48),
            "candidate_cache": value.get("candidate_cache", True)}


def store(root):
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Unsafe private provider root")
    root = root.resolve()
    for path in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if root == path or path in root.parents:
            raise ValueError("Use a separate private provider root")
    return private_dir(private_dir(root) / "provider-snapshots")


def clean_env():
    return {k: v for k, v in os.environ.items()
            if k not in ("IPINFO_TOKEN", "TWOIP_TOKEN", "MAXMIND_LICENSE_KEY", "MAXMIND_ACCOUNT_ID")}


def creation_log(family, directory):
    url = CAIDA + FOLDERS[family] + "/pfx2as-creation.log"
    path = directory / f"caida-v{family}.log"
    subprocess.run(["curl", "--disable", "--fail", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https", "--location",
                    "--max-redirs", "3", "--connect-timeout", "15", "--max-time", "60",
                    "--max-filesize", str(1024**2), "--output", str(path), url],
                   check=True, env=clean_env(), timeout=70)
    if not 0 < path.stat().st_size <= 1024**2:
        raise ValueError("Invalid CAIDA creation log size")
    return path.read_text(encoding="utf-8")


def caida_entries(text, family, now, max_age):
    result = {}
    pattern = re.compile(
        rf"(\d{{4}})/(\d{{2}})/routeviews-{COLLECTORS[family]}-(\d{{8}})-(\d{{4}})\.pfx2as\.gz")
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 3 or not all(v.isdecimal() for v in fields[:2]):
            raise ValueError("Unexpected CAIDA creation log format")
        match = pattern.fullmatch(fields[2])
        if not match:
            continue
        year, month, day, hour = match.groups()
        stamp = datetime.strptime(day + hour, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
        if stamp.strftime("%Y/%m") != year + "/" + month:
            raise ValueError("Inconsistent CAIDA snapshot path")
        if stamp > now or now - stamp > timedelta(days=max_age):
            continue
        url = fetch_bgp.caida_url(CAIDA + FOLDERS[family] + "/" + fields[2], family)
        current = result.get(stamp.date())
        if current is None or stamp > current[0]:
            result[stamp.date()] = (stamp, url)
    return result


def discover(directory, max_age, now=None):
    now = now or datetime.now(timezone.utc)
    entries = {f: caida_entries(creation_log(f, directory), f, now, max_age) for f in (4, 6)}
    common = entries[4].keys() & entries[6].keys()
    if not common:
        raise ValueError("No recent common CAIDA IPv4/IPv6 snapshot date")
    day = max(common)
    return {f: entries[f][day][1] for f in (4, 6)}


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe private file: {path.name}")
    return path


def read_json(path):
    path = regular(path)
    if path.stat().st_size > 128 * 1024:
        raise ValueError("Oversized generation metadata")
    return json.loads(path.read_text(encoding="utf-8"))


def current_generation(directory, verify=True):
    pointer = directory / "current.json"
    if not pointer.exists() and not pointer.is_symlink():
        return None, None
    record = read_json(pointer)
    name = record.get("generation")
    if record.get("schema_version") != 1 or not isinstance(name, str) or not GENERATION.fullmatch(name):
        raise ValueError("Invalid provider generation pointer")
    path = directory / name
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Missing or unsafe provider generation")
    private_dir(path)
    manifest_path = regular(path / "manifest.json")
    if checksum(manifest_path) != record.get("manifest_sha256"):
        raise ValueError("Provider generation manifest checksum mismatch")
    manifest = read_json(manifest_path)
    if manifest.get("schema_version") != 1 or set(manifest.get("files", {})) != set(FILES):
        raise ValueError("Incomplete provider generation")
    if verify:
        for name, metadata in manifest["files"].items():
            file = regular(path / name)
            if checksum(file) != metadata.get("database_sha256"):
                raise ValueError(f"Provider database checksum mismatch: {name}")
    return path, manifest


def active_evidence(root):
    path, _ = current_generation(store(root))
    if path is None:
        raise ValueError("No synchronized provider generation; run provider sync first")
    return path


def utc_timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Expected timezone-aware timestamp")
    return dt.astimezone(timezone.utc)


def freshness(manifest, config, now=None):
    now = now or datetime.now(timezone.utc)
    age = maintenance_settings(config)["max_checked_age_hours"]
    days = settings(config)[2]
    problems = []
    checked = utc_timestamp(manifest["checked_at"])
    if checked > now or now - checked > timedelta(hours=age):
        problems.append("generation check time expired or in future")
    for family in (4, 6):
        name = f"caida-pfx2as-v{family}.sqlite3"
        url = fetch_bgp.caida_url(manifest["files"][name]["url"], family)
        match = re.search(r"-(\d{8})-(\d{4})\.pfx2as\.gz$", url)
        stamp = datetime.strptime(match[1] + match[2], "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
        if stamp > now or now - stamp > timedelta(days=days):
            problems.append(f"CAIDA IPv{family} snapshot expired or in future")
    return problems


@contextmanager
def generation_lock(directory, shared=False):
    from private_lease import private_lease
    with private_lease(directory, "provider", shared=shared):
        yield


@contextmanager
def leased_evidence(root, config):
    directory = store(root)
    with generation_lock(directory, shared=True):
        path, manifest = current_generation(directory)
        if path is None:
            raise ValueError("No synchronized provider generation")
        problems = freshness(manifest, config)
        if problems:
            raise ValueError("Stale provider evidence: " + "; ".join(problems))
        yield path


def retention(directory, config, dry_run=True, now=None):
    opts = maintenance_settings(config)
    if not opts["retention_enabled"]:
        return []
    if not dry_run:
        from private_lease import require_exclusive
        require_exclusive(directory, "provider")
    now = now or datetime.now(timezone.utc)
    active, _ = current_generation(directory)
    if active is None:
        raise ValueError("Cannot prune without an active generation")
    entries = []
    allowed = set(FILES) | {"ipinfo-state.json", "manifest.json", ".ipinfo.lock"}
    for path in directory.iterdir():
        if not GENERATION.fullmatch(path.name):
            continue
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Unsafe generation directory")
        private_dir(path)
        actual = {f.name for f in path.iterdir()}
        if not set(FILES).issubset(actual) or not actual.issubset(allowed):
            raise ValueError("Unexpected generation contents")
        for file in path.iterdir():
            regular(file)
        manifest = read_json(path / "manifest.json")
        if manifest.get("schema_version") != 1 or set(manifest.get("files", {})) != set(FILES):
            raise ValueError("Invalid generation manifest")
        stamp = max(utc_timestamp(manifest["checked_at"]),
                    datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))
        entries.append((stamp, path))
    entries.sort(reverse=True)
    protected = {path for _, path in entries[:opts["keep_last"]]} | {active}
    targets = [path for stamp, path in entries if path not in protected
               and now - stamp >= timedelta(hours=opts["min_age_hours"])]
    for path in targets:
        if not dry_run:
            shutil.rmtree(path)
        print(f"Provider retention {'would remove' if dry_run else 'removed'}: {path.name}", flush=True)
    return targets


def health_write(directory, result):
    with tempfile.TemporaryDirectory(prefix=".health-", dir=directory) as tmp:
        path = Path(tmp) / "health.json"
        write_json(path, result)
        os.replace(path, directory / "health.json")
        fsync_dir(directory)


@contextmanager
def tracked_refresh(directory):
    started = datetime.now(timezone.utc).isoformat()
    health_write(directory, {"started_at": started, "status": "running"})
    try:
        yield
    except Exception as exc:
        # Never persist raw exceptions that could contain credentials.
        health_write(directory, {"started_at": started, "status": "failed",
                                 "error_type": type(exc).__name__,
                                 "finished_at": datetime.now(timezone.utc).isoformat()})
        raise
    else:
        health_write(directory, {"started_at": started, "status": "ok",
                                 "finished_at": datetime.now(timezone.utc).isoformat()})


def inspect_database(path, source, family, url, previous=None):
    path = regular(path)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Provider database integrity failure")
        rows = db.execute("SELECT source,input_sha256,checksum_matched,imported_at,row_count,schema_version FROM dataset").fetchall()
        if len(rows) != 1:
            raise ValueError("Invalid provider metadata")
        actual, digest, verified, imported, count, schema = rows[0]
        if (actual != source or not isinstance(digest, str) or not HEX.fullmatch(digest)
                or verified not in (0, 1) or schema != 1 or type(count) is not int
                or (source == "ipinfo-lite" and verified != 1)):
            raise ValueError("Unexpected provider metadata")
        families = dict(db.execute("SELECT family,COUNT(*) FROM evidence GROUP BY family"))
        if set(families) != ({4, 6} if family is None else {family}) or sum(families.values()) != count:
            raise ValueError("Unexpected provider row count or address families")
        floor = 100000 if family == 4 else 10000 if family == 6 else 1000000
        if count < floor or (previous and count * 2 < previous["rows"]):
            raise ValueError(f"Suspiciously small provider dataset: {source}")
    return {"source": source, "family": family, "url": url, "input_sha256": digest,
            "checksum_matched": bool(verified), "imported_at": imported, "rows": count,
            "database_sha256": checksum(path)}


def write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(value, handle, sort_keys=True, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def refresh(root, config):
    enabled, allow, max_age = settings(config)
    if not enabled:
        print("Provider sync disabled", flush=True)
        return None
    if not allow:
        raise ValueError("HTTPS-only BGP sources require explicit allow_unverified_bgp")
    directory = store(root)
    maintenance_settings(config)
    with generation_lock(directory), tracked_refresh(directory):
        previous, old_manifest = current_generation(directory)
        old_size = sum((previous / f).stat().st_size for f in FILES) if previous else 0
        if shutil.disk_usage(directory).free < MIN_FREE + old_size:
            raise ValueError("Insufficient free space for a complete provider generation")
        with tempfile.TemporaryDirectory(prefix=".sync-", dir=directory) as tmp:
            stage = Path(tmp)
            data = private_dir(stage / "data")
            print("Discovering latest common CAIDA snapshot", flush=True)
            urls = discover(stage, max_age)
            if previous is not None:
                # The IPinfo cache verifies both the archive digest and database hash.
                for name in ("ipinfo.sqlite3", "ipinfo-state.json"):
                    shutil.copy2(regular(previous / name), data / name)
            sync_ipinfo(data)
            for family in (4, 6):
                for source in ("caida-pfx2as", "ripe-ris"):
                    if shutil.disk_usage(directory).free < 2 * 1024**3:
                        raise ValueError("Insufficient reserve for BGP import")
                    name = f"{source}-v{family}.sqlite3"
                    fetch_bgp.sync(data, source, family,
                                   url=urls[family] if source == "caida-pfx2as" else None,
                                   allow_unverified=True,
                                   previous=previous / name if previous else None,
                                   previous_meta=old_manifest["files"][name] if old_manifest else None)
            records = {}
            for name, (source, family) in FILES.items():
                url = ("https://ipinfo.io/data/ipinfo_lite.csv.gz" if family is None else
                       urls[family] if source == "caida-pfx2as" else fetch_bgp.RIS.format(family=family))
                records[name] = inspect_database(data / name, source, family, url,
                    old_manifest["files"][name] if old_manifest else None)
                if family is not None:
                    records[name]["importer_sha256"] = fetch_bgp.importer_fingerprint()
            # All five databases passed checks before the active pointer changes.
            manifest = {"schema_version": 1, "checked_at": datetime.now(timezone.utc).isoformat(),
                        "files": records}
            write_json(data / "manifest.json", manifest)
            for name in (*FILES, "ipinfo-state.json"):
                with regular(data / name).open("rb") as handle:
                    os.fsync(handle.fileno())
            fsync_dir(data)
            name = "generation-" + uuid.uuid4().hex
            pointer = {"schema_version": 1, "generation": name,
                       "manifest_sha256": checksum(data / "manifest.json")}
            write_json(stage / "current.json", pointer)
            os.rename(data, directory / name)
            fsync_dir(directory)
            os.replace(stage / "current.json", directory / "current.json")
            fsync_dir(directory)
            print(f"Provider generation ready: {directory / name}", flush=True)
            # Retention is separate from the generation commit. Report any
            # cleanup failure without misrepresenting an already committed sync.
            try:
                retention(directory, config, dry_run=False)
            except InterruptedError:
                raise
            except (ValueError, KeyError, TypeError, OSError) as exc:
                print(f"Provider retention failed: {type(exc).__name__}", flush=True)
            return directory / name


@contextmanager
def updater_lock():
    """Acquire the global lock before any provider generation lock."""
    with LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/opt/maxmind-updater/config.yaml"))
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--plan", action="store_true")
    action.add_argument("--status", action="store_true")
    action.add_argument("--prune", action="store_true")
    action.add_argument("--prune-dry-run", action="store_true")
    args = parser.parse_args()
    try:
        with (nullcontext() if args.status else updater_lock()):
            config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
            enabled, allow, age = settings(config)
            if args.status:
                directory = store(args.root)
                with generation_lock(directory, shared=True):
                    path, manifest = current_generation(directory)
                    health_path = directory / "health.json"
                    health = read_json(health_path) if health_path.exists() else None
                    print(json.dumps({"generation": str(path) if path else None, "manifest": manifest,
                                      "freshness_errors": freshness(manifest, config) if manifest else ["no generation"],
                                      "last_attempt": health}, indent=2))
            elif args.prune or args.prune_dry_run:
                directory = store(args.root)
                with generation_lock(directory):
                    targets = retention(directory, config, dry_run=args.prune_dry_run)
                    print(f"Provider retention targets: {len(targets)}")
            elif args.plan:
                with tempfile.TemporaryDirectory(prefix=".plan-", dir=store(args.root)) as temp:
                    print(json.dumps(discover(Path(temp), age), indent=2))
            else:
                refresh(args.root, config)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Provider sync rejected: {exc}") from exc


if __name__ == "__main__":
    main()
