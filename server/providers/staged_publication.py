#!/usr/bin/env python3
"""Separate private DAT preparation from activation, without public distribution."""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
import yaml

import private_publication as pp
import routinator_health as rh
from sync_providers import (store, generation_lock, current_generation, freshness,
                            fsync_dir, utc_timestamp, regular)
from private_retention import pin_baseline, maintain

ARCHIVE = "prepared-publication.zip"
MAX_DAT = 512 * 1024**2
MAX_META = 128 * 1024
MAX_REPORT = 4 * 1024**2
NAMES = {"maxmind": "geoip-baseline.dat", "candidate": "geoip-candidate.dat"}
ERRORS = (ValueError, KeyError, TypeError, OSError, pp.ReleaseError,
          sqlite3.Error, subprocess.SubprocessError, zipfile.BadZipFile)


def json_digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=False,
                                     separators=(",", ":")).encode()).hexdigest()


def inputs(base, config):
    directory = Path(__file__).resolve().parent
    paths = sorted(list(directory.glob("*.py")) + list(directory.parent.glob("*.py")))
    return {"maxmind": pp.snapshot_hashes(base), "config": json_digest(config),
            "code": {str(p.relative_to(directory.parent)): pp.sha256(p) for p in paths},
            "policy": pp.sha256(directory / "organization-policy.json")}


def archive_target(root):
    path = root / ARCHIVE
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Unsafe prepared archive")
    return path


def require_candidate(config):
    pp.candidate_gate(config)
    if not rh.settings(config)["enabled"] or config["candidate_build"].get("rpki_source") != "routinator_http":
        raise ValueError("Staged candidate requires live Routinator health gate")


def accepted_health(root):
    path = regular(root / "rpki-health.json")
    if path.stat().st_size > MAX_META:
        raise ValueError("Oversized RPKI state")
    value = json.loads(path.read_text())
    if value.get("schema_version") != 1:
        raise ValueError("Invalid RPKI state")
    rh.counts(value["counts"])
    return value


def check_live_health(root, config, accepted, stage):
    if accepted_health(root) != accepted:
        raise ValueError("Accepted RPKI state changed; prepare again")
    if pp.sha256(regular(root / "vrps.json")) != accepted["vrp_sha256"]:
        raise ValueError("RPKI export changed or damaged")
    age = config["candidate_build"].get("rpki_max_age_hours", 24)
    live = rh.check_status(rh.fetch_status(stage), rh.settings(config), age, accepted["counts"])
    for field in ("version", "serial", "validation_start", "validation_done", "counts", "tals"):
        if live[field] != accepted[field]:
            raise ValueError("Routinator validation changed; prepare again")


def record(path, limit):
    path = regular(path)
    size = path.stat().st_size
    if not 0 < size <= limit:
        raise ValueError("Invalid prepared file size")
    return {"sha256": pp.sha256(path), "size": size}


def save_archive(root, metadata, files):
    target = archive_target(root)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as temp:
        path = Path(temp) / ARCHIVE
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_STORED) as z:
            for name, source in files.items():
                z.write(source, name)
            z.writestr("metadata.json", json.dumps(metadata, indent=2))
        path.chmod(0o600)
        # Re-read payload hashes before replacing the previous prepared slot.
        with tempfile.TemporaryDirectory(dir=temp) as verify:
            with open_archive(path) as (z, saved):
                if saved != metadata:
                    raise ValueError("Prepared metadata changed")
                for name in files:
                    extract(z, saved, name, Path(verify))
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(path, target)
        fsync_dir(root)


@contextmanager
def open_archive(path):
    path = regular(path)
    if path.stat().st_size > 2 * MAX_DAT + MAX_META + MAX_REPORT + 65536:
        raise ValueError("Oversized prepared archive")
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(names) != len(set(names)) or "metadata.json" not in names:
            raise ValueError("Invalid prepared archive layout")
        info = z.getinfo("metadata.json")
        if info.compress_type != zipfile.ZIP_STORED or not 0 < info.file_size <= MAX_META:
            raise ValueError("Invalid prepared metadata size")
        meta = json.loads(z.read(info))
        if meta.get("schema_version") != 1 or meta.get("prepared_mode") not in NAMES:
            raise ValueError("Invalid prepared metadata schema")
        expected = {NAMES["maxmind"]}
        if meta["prepared_mode"] == "candidate":
            expected |= {NAMES["candidate"], "candidate-report.json"}
        if set(names) != expected | {"metadata.json"} or set(meta["files"]) != expected:
            raise ValueError("Incomplete prepared archive")
        for name in expected:
            info = z.getinfo(name)
            item = meta["files"][name]
            limit = MAX_REPORT if name.endswith(".json") else MAX_DAT
            if (info.compress_type != zipfile.ZIP_STORED or type(item["size"]) is not int
                    or not 0 < item["size"] <= limit or item["size"] != info.file_size
                    or not isinstance(item["sha256"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])):
                raise ValueError("Invalid prepared file metadata")
        yield z, meta


def extract(z, meta, name, stage):
    # Only caller-selected canonical names; never extract arbitrary ZIP paths.
    path = stage / name
    with z.open(name) as source, path.open("xb") as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
    if record(path, MAX_REPORT if name.endswith(".json") else MAX_DAT) != meta["files"][name]:
        raise ValueError("Prepared payload checksum mismatch")
    return path


def prepare(base, root, config, mode, builder=None):
    root = pp.private_root(root)
    base = base.resolve()
    builder = (builder or pp.BUILDER).resolve()
    pp.configured_groups(config)
    if mode not in ("maxmind", "candidate", "auto"):
        raise ValueError("Invalid preparation mode")
    before = inputs(base, config)
    builder_hash = pp.sha256(builder)
    if shutil.disk_usage(root).free < 2 * 1024**3:
        raise ValueError("Insufficient space for staged publication")
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as tmp:
        stage = Path(tmp)

        def finish(actual, files, extra):
            if inputs(base, config) != before or pp.sha256(builder) != builder_hash:
                raise ValueError("Preparation inputs changed")
            meta = {"schema_version": 1, "prepared_mode": actual,
                    "prepared_at": datetime.now(timezone.utc).isoformat(),
                    "inputs": before, "builder_sha256": builder_hash,
                    "files": {n: record(p, MAX_REPORT if n.endswith(".json") else MAX_DAT)
                              for n, p in files.items()}, **extra}
            save_archive(root, meta, files)
            print(f"Prepared private {actual} slot: {root / ARCHIVE}", flush=True)
            return meta

        saving = False
        if mode != "maxmind":
            try:
                require_candidate(config)
                if builder != pp.BUILDER.resolve():
                    raise ValueError("Candidate requires managed converter")
                with pp.prepared_candidate(base, root, config) as bundle:
                    _, generation = current_generation(store(root))
                    if generation is None:
                        raise ValueError("Missing provider generation")
                    dat = pp.verify_candidate(bundle, base, config, builder,
                                              root / "vrps.json", generation)
                    health = accepted_health(root)
                    report = json.loads((bundle / "candidate-report.json").read_text())
                    if report["rpki"]["vrp_sha256"] != health["vrp_sha256"]:
                        raise ValueError("Candidate health provenance mismatch")
                    check_live_health(root, config, health, stage)
                    saving = True
                    return finish("candidate", {NAMES["maxmind"]: bundle / NAMES["maxmind"],
                                  NAMES["candidate"]: dat,
                                  "candidate-report.json": bundle / "candidate-report.json"},
                                  {"generation": generation, "rpki_health": health})
            except ERRORS as exc:
                if mode != "auto" or saving:
                    raise
                print(f"Candidate preparation unavailable ({type(exc).__name__}); preparing MaxMind", flush=True)
        baseline = pp.baseline_build(base, config, builder, stage)
        return finish("maxmind", {NAMES["maxmind"]: baseline}, {})


@contextmanager
def candidate_lease(root, config, meta, stage):
    require_candidate(config)
    if meta["prepared_mode"] != "candidate":
        raise ValueError("No prepared candidate")
    directory = store(root)
    with generation_lock(directory, shared=True):
        _, generation = current_generation(directory)
        if generation is None or generation != meta["generation"] or freshness(generation, config):
            raise ValueError("Prepared provider generation changed or expired")
        check_live_health(root, config, meta["rpki_health"], stage)
        yield


def activate(base, root, config, mode):
    root = pp.private_root(root)
    pp.configured_groups(config)
    if mode not in ("maxmind", "candidate", "auto"):
        raise ValueError("Invalid activation mode")
    with tempfile.TemporaryDirectory(prefix=".activate-", dir=root) as tmp:
        stage = Path(tmp)
        with open_archive(archive_target(root)) as (z, meta):
            now = datetime.now(timezone.utc)
            prepared = utc_timestamp(meta["prepared_at"])
            if prepared > now or now - prepared > timedelta(hours=24):
                raise ValueError("Prepared slot expired; prepare again")
            if meta["inputs"] != inputs(base, config):
                raise ValueError("Prepared MaxMind/config/code changed; prepare again")
            baseline = extract(z, meta, NAMES["maxmind"], stage)

            def commit(dat, actual):
                if meta["inputs"] != inputs(base, config):
                    raise ValueError("Activation inputs changed")
                manifest = pp.select_and_publish(dat, config, root / "publication", stage)
                if actual == "maxmind":
                    pin_baseline(root, manifest["sha256"])
                maintain(root, config, candidates=False)
                print(f"Activated prepared {actual}: {manifest['sha256']}", flush=True)
                return manifest

            committing = False
            if mode != "maxmind":
                try:
                    with candidate_lease(root, config, meta, stage):
                        dat = extract(z, meta, NAMES["candidate"], stage)
                        extract(z, meta, "candidate-report.json", stage)
                        committing = True
                        return commit(dat, "candidate")
                except ERRORS as exc:
                    if mode != "auto" or committing:
                        raise
                    print(f"Prepared candidate unavailable ({type(exc).__name__}); using staged MaxMind", flush=True)
            return commit(baseline, "maxmind")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "activate"))
    parser.add_argument("--mode", choices=("maxmind", "candidate", "auto"), required=True)
    parser.add_argument("--base", type=Path, default=Path("/opt/maxmind-updater"))
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    args = parser.parse_args()
    try:
        with pp.LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((args.base / "config.yaml").read_text())
            (prepare if args.action == "prepare" else activate)(args.base, args.root, config, args.mode)
    except ERRORS as exc:
        raise SystemExit(f"Staged publication rejected: {exc}") from exc


if __name__ == "__main__":
    main()
