#!/usr/bin/env python3
"""Private atomic RPKI snapshots; capture from an already running local RP.

This stage does not manage Routinator's lifecycle or publish any GeoIP data.
"""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import math
from urllib.parse import urlsplit
import os
import re
import stat
import sqlite3
import shutil
import zipfile
import subprocess
import tempfile
import uuid

import yaml
import routinator_health as rh
from rpki_disk import build as build_index, DiskVRPs
from private_publication import private_root, LOCK
from sync_providers import regular, read_json, write_json, fsync_dir
from import_evidence import checksum
from fetch_providers import private_dir, ProviderError

GEN = re.compile(r"generation-[0-9a-f]{32}")
FILES = {"vrps.json": 256 * 1024**2, "status-before.json": 16 * 1024**2,
         "status.json": 16 * 1024**2, "health.json": 128 * 1024,
         "vrps.sqlite3": 512 * 1024**2}
ERRORS = (ValueError, KeyError, TypeError, OSError, ProviderError, subprocess.SubprocessError, sqlite3.Error, zipfile.BadZipFile)


def network_cycle(raw):
    """0.16.2 initial cache-only run has no collector metrics.

    Evidence of network attempts is necessary, not proof every repository
    was updated. Existing health and freshness gates still apply.
    """
    for key in ("rrdp", "rsync"):
        if not isinstance(raw.get(key), dict):
            raise ValueError(f"Missing Routinator {key} update metrics")
    return any(raw[key] for key in ("rrdp", "rsync"))


def repository_summary(raw):
    """Bounded diagnostic summary; omit URL paths, queries and credentials."""
    rows = []
    summary = {}
    for kind in ("rrdp", "rsync"):
        metrics = raw.get(kind, {})
        if not isinstance(metrics, dict):
            continue
        failures = 0
        for uri, item in metrics.items():
            if not isinstance(item, dict):
                continue
            status = item.get("status")
            if status not in ((200, 304) if kind == "rrdp" else (0,)):
                failures += 1
            duration = item.get("duration")
            if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
                continue
            try:
                host = urlsplit(uri).hostname or "(unknown)"
            except ValueError:
                host = "(unknown)"
            rows.append({"protocol": kind, "host": host[:253], "seconds": round(duration, 3),
                         "status": status if type(status) is int else None})
        summary[kind] = {"repositories": len(metrics), "failed": failures}
    summary["slowest"] = sorted(rows, key=lambda x: x["seconds"], reverse=True)[:8]
    return summary


def policy(config):
    options = rh.settings(config)
    age = config.get("candidate_build", {}).get("rpki_max_age_hours", 24)
    if not options["enabled"] or type(age) is not int or not 1 <= age <= 48:
        raise ValueError("Snapshots require enabled RPKI health and a valid age limit")
    return options, age


def store(root):
    return private_dir(private_root(root) / "rpki-snapshots")


@contextmanager
def lock(directory, shared=False):
    fd = os.open(directory / ".snapshot.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield


def record(path, limit):
    path = regular(path)
    st = path.lstat()
    if st.st_uid != os.geteuid() or st.st_nlink != 1 or st.st_mode & 0o077 or not 0 < st.st_size <= limit:
        raise ValueError(f"Unsafe snapshot payload: {path.name}")
    return {"size": st.st_size, "sha256": checksum(path)}


def content_digest(vrps):
    """Hash effective VRP authorization tuples, ignoring order, duplicates,
    export timestamps and dominated maxLength entries for the same prefix/ASN."""
    if isinstance(vrps, DiskVRPs):
        return vrps.effective_sha256
    h = hashlib.sha256(b"mmu-effective-vrp-v1\n")
    for family in (4, 6):
        for length, table in sorted(vrps.tables[family].items()):
            for start in sorted(table):
                for asn, maximum in sorted(table[start].items()):
                    h.update(f"{family}:{length}:{start}:{asn}:{maximum}\n".encode("ascii"))
    return h.hexdigest()


def read_status(path):
    record(path, 16 * 1024**2)
    return rh.obj(json.loads(path.read_text(encoding="utf-8")))


def download_vrps(path):
    subprocess.run(["curl", "--disable", "--noproxy", "*", "--proto", "=http",
                    "--fail", "--silent", "--show-error", "--connect-timeout", "5",
                    "--max-time", "120", "--max-filesize", str(FILES["vrps.json"]),
                    "--output", str(path), "http://127.0.0.1:8323/json"],
                   check=True, timeout=130, env={"PATH": os.defpath})
    path.chmod(0o600)


def current(directory, config, *, require_fresh=True, now=None):
    """Caller holds a shared/exclusive snapshot lock. Verify all stored bytes."""
    now = now or datetime.now(timezone.utc)
    pointer = directory / "current.json"
    if not pointer.exists() and not pointer.is_symlink():
        return None
    record(pointer, 128 * 1024)
    ptr = read_json(pointer)
    name = ptr["generation"]
    if (ptr.get("schema_version") != 2 or not isinstance(name, str) or not GEN.fullmatch(name)
            or not isinstance(ptr.get("manifest_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", ptr["manifest_sha256"])):
        raise ValueError("Invalid RPKI snapshot pointer")
    return verify_generation(directory, config, name, expected_digest=ptr["manifest_sha256"],
                             require_fresh=require_fresh, now=now)


def verify_generation(directory, config, name, *, expected_digest=None, require_fresh=True, now=None):
    """Verify one named immutable generation under the snapshot lock."""
    now = now or datetime.now(timezone.utc)
    options, age = policy(config)
    if not isinstance(name, str) or not GEN.fullmatch(name):
        raise ValueError("Invalid RPKI generation name")
    path = directory / name
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Missing or unsafe RPKI generation")
    private_dir(path)
    manifest_path = path / "manifest.json"
    manifest_digest = record(manifest_path, 128 * 1024)["sha256"]
    if expected_digest is not None and manifest_digest != expected_digest:
        raise ValueError("RPKI snapshot manifest checksum mismatch")
    meta = read_json(manifest_path)
    if (meta.get("schema_version") != 2 or meta.get("generation") != name
            or meta.get("source") != "routinator_http" or set(meta["files"]) != set(FILES)
            or set(p.name for p in path.iterdir()) != set(FILES) | {"manifest.json"}):
        raise ValueError("Invalid RPKI generation layout")
    for filename, limit in FILES.items():
        if record(path / filename, limit) != meta["files"][filename]:
            raise ValueError(f"RPKI snapshot payload checksum mismatch: {filename}")
    captured = rh.stamp(meta["captured_at"])
    if captured > now:
        raise ValueError("RPKI snapshot captured in future")
    stored_options = rh.settings({"rpki_health": meta["health_policy"]})
    stored_age = meta["max_age_hours"]
    if not stored_options["enabled"] or type(stored_age) is not int or not 1 <= stored_age <= 48:
        raise ValueError("Invalid recorded RPKI policy")
    previous = meta["previous_counts"]
    before_raw = read_status(path / "status-before.json")
    after_raw = read_status(path / "status.json")
    # Replay the original health gate at the actual observation times.
    before_at, after_at = rh.stamp(meta["observed_before"]), rh.stamp(meta["observed_after"])
    if not before_at <= after_at <= captured:
        raise ValueError("Invalid snapshot observation times")
    before = rh.check_status(before_raw, stored_options, stored_age, previous, before_at)
    after = rh.check_status(after_raw, stored_options, stored_age, previous, after_at)
    vrps = DiskVRPs(path / "vrps.sqlite3")
    try:
        if vrps.digest != meta["files"]["vrps.json"]["sha256"]:
            raise ValueError("VRP index source checksum mismatch")
        if not 0 <= captured.timestamp() - vrps.generated <= stored_age * 3600:
            raise ValueError("Invalid indexed VRP age")
        rh.check_export(before, after, vrps)
        health = read_json(path / "health.json")
        if health != dict(after, schema_version=1, vrp_sha256=vrps.digest):
            raise ValueError("RPKI snapshot health provenance mismatch")
        if meta["vrp_sha256"] != vrps.digest or meta["vrp_content_sha256"] != content_digest(vrps):
            raise ValueError("RPKI snapshot VRP digest mismatch")
        start = rh.stamp(after["validation_start"])
        expires = start + timedelta(hours=stored_age)
        if rh.stamp(meta["expires_at"]) != expires:
            raise ValueError("Invalid RPKI snapshot expiry")
        if captured > expires:
            raise ValueError("RPKI snapshot expired before capture")
        if require_fresh:
            if now > min(expires, start + timedelta(hours=age)):
                raise ValueError("RPKI snapshot expired")
            # A stricter current configuration must not be bypassed by saved metadata.
            rh.check_status(before_raw, options, age, previous, before_at)
            rh.check_status(after_raw, options, age, previous, after_at)
        return path, meta, vrps, health
    except BaseException:
        vrps.close()
        raise


@contextmanager
def leased_snapshot(root, config):
    directory = store(root)
    with lock(directory, shared=True):
        result = current(directory, config)
        if result is None:
            raise ValueError("No accepted RPKI snapshot")
        try:
            yield result
        finally:
            result[2].close()


def capture(root, config, *, session=None):
    """Stage both status samples and VRPs, then atomically commit a pointer.

    An optional managed session yields its fresh-validation start boundary.
    Exit it (including confirmed shutdown) before parsing or accepting VRPs.
    """
    options, age = policy(config)
    directory = store(root)
    with lock(directory):
        old = current(directory, config, require_fresh=False)
        previous = old[3]["counts"] if old else rh.previous_counts(Path(root))
        previous_done = rh.stamp(old[3]["validation_done"]) if old else None
        # Do not keep the previous full VRP index resident during the next capture.
        if old:
            old[2].close()
        del old
        with tempfile.TemporaryDirectory(prefix=".capture-", dir=directory) as tmp:
            stage = Path(tmp)
            with (session(stage) if session else nullcontext(None)) as started:
                attempts = 3 if started is not None else 1
                for attempt in range(1, attempts + 1):
                    before_raw = rh.fetch_status(stage)
                    observed_before = datetime.now(timezone.utc)
                    before = rh.check_status(before_raw, options, age, previous, observed_before)
                    (stage / "status.json").unlink(missing_ok=True)
                    write_json(stage / "status-before.json", before_raw)
                    download_vrps(stage / "vrps.json")
                    after_raw = rh.fetch_status(stage)
                    observed_after = datetime.now(timezone.utc)
                    after = rh.check_status(after_raw, options, age, previous, observed_after)
                    if started is not None:
                        if not network_cycle(before_raw) or not network_cycle(after_raw):
                            raise ValueError("Managed Routinator returned cache-only validation")
                        print("[RPKI] Repository update summary: " + json.dumps(repository_summary(after_raw), sort_keys=True), flush=True)
                        for sample in (before, after):
                            if rh.stamp(sample["validation_done"]) < started:
                                raise ValueError("Managed Routinator did not complete a fresh validation")
                    if rh.same_completed_validation(before, after):
                        break
                    fields = [key for key in ("version", "serial", "validation_done", "counts", "tals")
                              if before[key] != after[key]]
                    print(f"[RPKI] Inconsistent export attempt {attempt}/{attempts}; "
                          f"changed fields: {', '.join(fields)}; "
                          f"serial {before['serial']} -> {after['serial']}; "
                          f"completed {before['validation_done']} -> {after['validation_done']}",
                          flush=True)
                    if attempt == attempts:
                        raise ValueError("Routinator validation changed during VRP download; retry")
                    # Discard the whole sample set. Retry while the same managed
                    # validator is alive, without parsing VRPs or changing gates.
                    for name in ("status-before.json", "status.json", "vrps.json"):
                        (stage / name).unlink(missing_ok=True)
            # In managed mode, the validator and its children are already stopped.
            if session:
                print("[RPKI] Verifying saved VRPs after validator shutdown", flush=True)
            build_index(stage / "vrps.json", stage / "vrps.sqlite3", age)
            vrps = DiskVRPs(stage / "vrps.sqlite3")
            try:
                rh.check_export(before, after, vrps)
                if started is not None and vrps.generated < int(started.timestamp()):
                    raise ValueError("Managed Routinator did not complete a fresh validation")
                digest, effective = vrps.digest, content_digest(vrps)
            finally:
                vrps.close()
            if previous_done is not None and rh.stamp(after["validation_done"]) < previous_done:
                raise ValueError("RPKI completed validation moved backwards")
            (stage / "status.json").unlink(missing_ok=True)
            write_json(stage / "status.json", after_raw)
            write_json(stage / "health.json", dict(after, schema_version=1, vrp_sha256=digest))
            with (stage / "vrps.json").open("rb") as handle:
                os.fsync(handle.fileno())
            name = "generation-" + uuid.uuid4().hex
            captured = datetime.now(timezone.utc)
            expires = rh.stamp(after["validation_start"]) + timedelta(hours=age)
            if captured > expires:
                raise ValueError("RPKI snapshot expired during capture")
            meta = {"schema_version": 2, "source": "routinator_http", "generation": name,
                    "captured_at": captured.isoformat(), "expires_at": expires.isoformat(),
                    "observed_before": observed_before.isoformat(), "observed_after": observed_after.isoformat(),
                    "health_policy": options, "max_age_hours": age, "previous_counts": previous,
                    "vrp_sha256": digest, "vrp_content_sha256": effective,
                    "files": {n: record(stage / n, limit) for n, limit in FILES.items()}}
            write_json(stage / "manifest.json", meta)
            fsync_dir(stage)
            target = directory / name
            os.rename(stage, target)
            fsync_dir(directory)
            # If a pointer write fails, the old pointer is untouched. A complete
            # unreferenced generation may remain for future retention.
            with tempfile.TemporaryDirectory(prefix=".pointer-", dir=directory) as p:
                ptr = Path(p) / "current.json"
                write_json(ptr, {"schema_version": 2, "generation": name,
                                 "manifest_sha256": checksum(target / "manifest.json")})
                os.replace(ptr, directory / "current.json")
                fsync_dir(directory)
            return meta


def quarantine_record(path):
    """Only inspect a private, flat, possibly partially deleted quarantine."""
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError(f"Unsafe snapshot quarantine: {path.name}")
    for child in path.iterdir():
        if child.name not in set(FILES) | {"manifest.json"}:
            raise ValueError(f"Unknown quarantine payload: {child.name}")
        st = child.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_nlink != 1 or st.st_mode & 0o077):
            raise ValueError(f"Unsafe quarantine payload: {child.name}")


def prune(root, config, *, dry_run=True, keep_last=3, min_age_hours=48, protect=(),
          now=None, resume_prune=False):
    """Explicit private maintenance only; caller holds global updater lock.

    Verify every generation before deletion. Preserve current, newest,
    prepared archive provenance and caller-supplied evidence pins.
    Never touch incomplete staging dirs or the Routinator cache.
    """
    from staged_publication import ARCHIVE, open_archive
    if type(keep_last) is not int or not 2 <= keep_last <= 100:
        raise ValueError("keep_last must be 2..100")
    if type(min_age_hours) is not int or min_age_hours < 48:
        raise ValueError("min_age_hours must be at least 48")
    now = now or datetime.now(timezone.utc)
    directory = store(root)
    with lock(directory):
        active = current(directory, config, require_fresh=False, now=now)
        if active is None:
            raise ValueError("Cannot prune without a current RPKI snapshot")
        active_path, active_meta, index, _ = active
        index.close()
        records = {active_path.name: active_meta}
        quarantines = {}
        for path in sorted(directory.iterdir()):
            if path.name in (".snapshot.lock", "current.json"):
                continue
            if path.name.startswith(".prune-") and GEN.fullmatch(path.name[len(".prune-"):]):
                if not resume_prune:
                    raise ValueError("Interrupted retention; inspect with --resume-prune (dry-run)")
                quarantine_record(path)
                quarantines[path.name[len(".prune-"):]] = path
                continue
            if not GEN.fullmatch(path.name):
                raise ValueError(f"Unknown or incomplete snapshot entry: {path.name}")
            if path.name == active_path.name:
                continue
            _, meta, index, _ = verify_generation(directory, config, path.name,
                                                  require_fresh=False, now=now)
            index.close()
            records[path.name] = meta
        if set(quarantines) & set(records):
            raise ValueError("Snapshot quarantine conflicts with live generation")
        protected = {active_path.name}
        for name in protect:
            if name not in records:
                raise ValueError("Explicit protected RPKI generation missing")
            protected.add(name)
        archive = Path(root) / ARCHIVE
        if archive.exists() or archive.is_symlink():
            record(archive, 2 * 512 * 1024**2 + 5 * 1024**2)
            with open_archive(archive) as (_, meta):
                if "rpki_snapshot" in meta:
                    saved = meta["rpki_snapshot"]
                    name = saved["generation"]
                    if records.get(name) != saved:
                        raise ValueError("Prepared RPKI snapshot missing or mismatched")
                    protected.add(name)
                elif (meta["prepared_mode"] == "candidate"
                      and config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot"):
                    raise ValueError("Prepared candidate has no snapshot provenance")
        ordered = sorted(records, key=lambda n: (rh.stamp(records[n]["captured_at"]), n),
                         reverse=True)
        protected.update(ordered[:keep_last])
        targets = [n for n in ordered if n not in protected and
                   now - rh.stamp(records[n]["captured_at"]) >= timedelta(hours=min_age_hours)
                   and now > rh.stamp(records[n]["expires_at"])]
        result = {"dry_run": dry_run, "current": active_path.name,
                  "protected": sorted(protected), "targets": targets,
                  "resume_targets": sorted(quarantines),
                  "payload_bytes": sum(item["size"] for n in targets
                                       for item in records[n]["files"].values())}
        if not dry_run:
            for name in sorted(quarantines):
                shutil.rmtree(quarantines[name])
                fsync_dir(directory)
            for name in targets:
                # Commit removal from the live store before deleting bytes.
                # A crash leaves a recognizable private quarantine, not a
                # partially destroyed live generation. Resume is explicit.
                target = directory / (".prune-" + name)
                if target.exists() or target.is_symlink():
                    raise ValueError("Snapshot quarantine already exists")
                os.rename(directory / name, target)
                fsync_dir(directory)
                shutil.rmtree(target)
                fsync_dir(directory)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "inspect", "prune"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="Delete eligible snapshots (prune only)")
    parser.add_argument("--keep-last", type=int, default=3)
    parser.add_argument("--min-age-hours", type=int, default=48)
    parser.add_argument("--protect-generation", action="append", default=[])
    parser.add_argument("--resume-prune", action="store_true",
                        help="Include interrupted retention quarantines in plan")
    args = parser.parse_args()
    if args.action != "prune" and (args.apply or args.resume_prune or args.protect_generation or args.keep_last != 3 or args.min_age_hours != 48):
        parser.error("Retention options require prune")
    try:
        config = yaml.safe_load(args.config.read_text())
        if args.action == "capture":
            with LOCK.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                print(json.dumps(capture(args.root, config), indent=2))
        elif args.action == "prune":
            with LOCK.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                print(json.dumps(prune(args.root, config, dry_run=not args.apply,
                                       keep_last=args.keep_last, min_age_hours=args.min_age_hours,
                                       protect=args.protect_generation,
                                       resume_prune=args.resume_prune), indent=2))
        else:
            with leased_snapshot(args.root, config) as (_, meta, _, health):
                print(json.dumps({"manifest": meta, "health": health}, indent=2))
    except ERRORS as exc:
        raise SystemExit(f"RPKI snapshot rejected: {exc}") from exc


if __name__ == "__main__":
    main()
