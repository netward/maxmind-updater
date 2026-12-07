#!/usr/bin/env python3
"""Separate private DAT preparation from activation, without public distribution."""
from contextlib import contextmanager, ExitStack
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
from build_candidate import effective_routes, route_records
from compare_providers import interval_segments
from reconcile_providers import open_evidence
from rpki_guard import refresh_local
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
    if not rh.settings(config)["enabled"] or config["candidate_build"].get("rpki_source") not in ("routinator_http", "routinator_snapshot"):
        raise ValueError("Staged candidate requires verified Routinator health gate")


def accepted_health(root):
    path = regular(root / "rpki-health.json")
    if path.stat().st_size > MAX_META:
        raise ValueError("Oversized RPKI state")
    value = json.loads(path.read_text())
    if value.get("schema_version") != 1:
        raise ValueError("Invalid RPKI state")
    rh.counts(value["counts"])
    return value


def check_added_routes(evidence, baseline, candidate, vrps, mode, *, allow_unverified=False):
    """Revalidate only additions against the same immutable BGP generation.

    The preparation proved the matching IPinfo origin in both BGP sources.
    The effective longest-prefix origin cannot change in that fixed evidence.
    Invalid routes remain masks, so a newly invalid more-specific route cannot
    silently inherit an approved parent. New approvals never expand the DAT.
    """
    if mode not in ("reject_invalid", "require_valid"):
        raise ValueError("Invalid staged RPKI policy")
    if type(allow_unverified) is not bool:
        raise ValueError("Invalid staged BGP verification policy")
    old, new = pp.read_dat(baseline), pp.read_dat(candidate)
    if old.keys() != new.keys():
        raise ValueError("Prepared DAT tags differ")
    for family in (4, 6):
        added = pp.union(r for tag in old for r in pp.difference(new[tag][family], old[tag][family]))
        if not added:
            continue
        for source in ("caida-pfx2as", "ripe-ris"):
            name = f"{source}-v{family}"
            with ExitStack() as stack:
                # Match build_candidate.run: HTTPS-only BGP evidence is allowed
                # only by explicit opt-in; the generation hashes remain mandatory.
                db, _ = open_evidence(stack, regular(evidence / (name + ".sqlite3")),
                                      source, not allow_unverified)
                if db.execute("SELECT DISTINCT family FROM evidence").fetchall() != [(family,)]:
                    raise ValueError(f"Unexpected BGP evidence family: {name}")
                routes = effective_routes(route_records(db, family, vrps, mode, rpki_ranges=added))
                wanted = ((a, b, True) for a, b in added)
                for a, b, required, origin in interval_segments(wanted, routes):
                    if a > added[-1][1]:
                        break
                    if required and origin is None:
                        raise ValueError(f"Prepared addition no longer passes RPKI: {name}")
            print(f"Prepared additions revalidated: {name}", flush=True)


def check_live_health(root, config, accepted, stage, evidence=None, baseline=None, candidate=None):
    if accepted_health(root) != accepted:
        raise ValueError("Accepted RPKI state changed; prepare again")
    if pp.sha256(regular(root / "vrps.json")) != accepted["vrp_sha256"]:
        raise ValueError("RPKI export changed or damaged")
    age = config["candidate_build"].get("rpki_max_age_hours", 24)
    options = rh.settings(config)
    live = rh.check_status(rh.fetch_status(stage), options, age, accepted["counts"])
    if rh.same_completed_validation(live, accepted):
        return
    if evidence is None or baseline is None or candidate is None:
        raise ValueError("Routinator completed validation changed; missing revalidation evidence")
    now = datetime.now(timezone.utc)
    start = rh.stamp(accepted["validation_start"])
    if not timedelta(0) <= now - start <= timedelta(hours=age):
        raise ValueError("Prepared RPKI snapshot expired; prepare again")
    print("Routinator completed validation changed; revalidating prepared additions", flush=True)
    # Fetch and verify a coherent current export in a private temporary root.
    # Seed its count history from the accepted snapshot, never overwrite the
    # export or health state to which the prepared archive is bound.
    with tempfile.TemporaryDirectory(prefix=".live-rpki-", dir=stage) as tmp:
        live_root = Path(tmp)
        (live_root / "rpki-health.json").write_text(json.dumps(accepted))
        vrps = refresh_local(live_root, age, health=options)
        fresh = accepted_health(live_root)
        if fresh["vrp_sha256"] != vrps.digest:
            raise ValueError("Live RPKI export provenance mismatch")
        _, allow_unverified = pp.candidate_settings(config)
        check_added_routes(evidence, baseline, candidate, vrps,
                           config["candidate_build"]["rpki_mode"],
                           allow_unverified=allow_unverified)
        latest = rh.check_status(rh.fetch_status(live_root), options, age, accepted["counts"])
        if not rh.same_completed_validation(latest, fresh):
            raise ValueError("Routinator validation changed during revalidation; retry activation")
    print("Prepared additions pass current RPKI policy; DAT rebuild not required", flush=True)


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
                    evidence, generation = current_generation(store(root))
                    if generation is None:
                        raise ValueError("Missing provider generation")
                    with ExitStack() as stack:
                        if config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot":
                            from rpki_snapshot import leased_snapshot
                            _, snapshot, vrps, health = stack.enter_context(leased_snapshot(root, config))
                            dat = pp.verify_candidate(bundle, base, config, builder, None, generation, vrps=vrps)
                            extra = {"rpki_snapshot": snapshot}
                        else:
                            dat = pp.verify_candidate(bundle, base, config, builder,
                                                      root / "vrps.json", generation)
                            health = accepted_health(root)
                            extra = {}
                        report = json.loads((bundle / "candidate-report.json").read_text())
                        if report["rpki"]["vrp_sha256"] != health["vrp_sha256"]:
                            raise ValueError("Candidate health provenance mismatch")
                        if not extra:
                            check_live_health(root, config, health, stage, evidence,
                                              bundle / NAMES["maxmind"], dat)
                        saving = True
                        return finish("candidate", {NAMES["maxmind"]: bundle / NAMES["maxmind"],
                                      NAMES["candidate"]: dat,
                                      "candidate-report.json": bundle / "candidate-report.json"},
                                      {"generation": generation, "rpki_health": health, **extra})
            except InterruptedError:
                raise
            except ERRORS as exc:
                if mode != "auto" or saving:
                    raise
                print(f"Candidate preparation unavailable ({type(exc).__name__}); preparing MaxMind", flush=True)
        baseline = pp.baseline_build(base, config, builder, stage)
        return finish("maxmind", {NAMES["maxmind"]: baseline}, {})


@contextmanager
def candidate_lease(root, config, meta, stage, baseline=None, candidate=None):
    require_candidate(config)
    if meta["prepared_mode"] != "candidate":
        raise ValueError("No prepared candidate")
    directory = store(root)
    with generation_lock(directory, shared=True):
        evidence, generation = current_generation(directory)
        if generation is None or generation != meta["generation"] or freshness(generation, config):
            raise ValueError("Prepared provider generation changed or expired")
        if config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot":
            from rpki_snapshot import leased_snapshot
            prepared = meta["rpki_snapshot"]
            accepted = meta["rpki_health"]
            now = datetime.now(timezone.utc)
            age = config["candidate_build"].get("rpki_max_age_hours", 24)
            if (prepared["vrp_sha256"] != accepted["vrp_sha256"]
                    or now > min(rh.stamp(prepared["expires_at"]),
                                 rh.stamp(accepted["validation_start"]) + timedelta(hours=age))):
                raise ValueError("Prepared RPKI snapshot expired or mismatched; prepare again")
            with leased_snapshot(root, config) as (_, current, vrps, health):
                if rh.stamp(health["validation_done"]) < rh.stamp(accepted["validation_done"]):
                    raise ValueError("RPKI validation moved backwards")
                previous, latest = rh.counts(accepted["counts"]), rh.counts(health["counts"])
                drop = rh.settings(config)["max_drop_percent"]
                if any((previous[k] - latest[k]) * 100 > previous[k] * drop for k in previous):
                    raise ValueError("RPKI regression since preparation")
                if current["vrp_content_sha256"] != prepared["vrp_content_sha256"]:
                    if evidence is None or baseline is None or candidate is None:
                        raise ValueError("Missing revalidation evidence")
                    _, allow = pp.candidate_settings(config)
                    check_added_routes(evidence, baseline, candidate, vrps,
                                       config["candidate_build"]["rpki_mode"], allow_unverified=allow)
                now = datetime.now(timezone.utc)
                if (now > min(rh.stamp(current["expires_at"]),
                              rh.stamp(health["validation_start"]) + timedelta(hours=age),
                              rh.stamp(prepared["expires_at"]),
                              rh.stamp(accepted["validation_start"]) + timedelta(hours=age))
                        or freshness(generation, config, now)):
                    raise ValueError("Evidence expired during offline revalidation")
                yield
        else:
            check_live_health(root, config, meta["rpki_health"], stage, evidence, baseline, candidate)
            if freshness(generation, config):
                raise ValueError("Prepared provider generation expired during revalidation")
            yield


def pin_prepared_baseline(root, config, baseline, stage):
    """Preserve the verified staged baseline without selecting it as active.

    The caller holds the updater lock and has checked the prepared inputs
    and baseline hash. Use the normal publisher in a private scratch channel
    to validate and create the immutable release; move only that release.
    Never copy scratch flat endpoints or its latest.json into the real channel.
    """
    from fetch_providers import private_dir
    from private_retention import release_record

    channel = private_dir(root / "publication")
    releases = channel / "releases"
    if releases.is_symlink() or (releases.exists() and not releases.is_dir()):
        raise ValueError("Unsafe private release store")
    releases.mkdir(mode=0o755, exist_ok=True)
    digest = pp.sha256(baseline)
    target = releases / digest
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(prefix=".baseline-release-", dir=stage) as tmp:
            scratch = Path(tmp)
            manifest = pp.select_and_publish(baseline, config, scratch / "publication", scratch)
            if manifest["sha256"] != digest:
                raise ValueError("Unexpected staged baseline digest")
            source = scratch / "publication" / "releases" / digest
            release_record(source)
            if target.exists() or target.is_symlink():
                raise ValueError("Baseline release appeared during commit")
            os.rename(source, target)
            fsync_dir(releases)
            fsync_dir(channel)
    release_record(target)
    pin_baseline(root, digest)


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
                if actual == "candidate":
                    pin_prepared_baseline(root, config, baseline, stage)
                    if meta["inputs"] != inputs(base, config):
                        raise ValueError("Activation inputs changed during baseline staging")
                manifest = pp.select_and_publish(dat, config, root / "publication", stage)
                if actual == "maxmind":
                    pin_baseline(root, manifest["sha256"])
                maintain(root, config, candidates=False)
                print(f"Activated prepared {actual}: {manifest['sha256']}", flush=True)
                return manifest

            committing = False
            if mode != "maxmind":
                try:
                    if meta["prepared_mode"] != "candidate":
                        raise ValueError("No prepared candidate")
                    dat = extract(z, meta, NAMES["candidate"], stage)
                    extract(z, meta, "candidate-report.json", stage)
                    with candidate_lease(root, config, meta, stage, baseline, dat):
                        committing = True
                        return commit(dat, "candidate")
                except InterruptedError:
                    raise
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
