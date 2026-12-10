#!/usr/bin/env python3
"""Offline integrated preparation and separate fenced GeoIP/module commits."""
import argparse
from contextlib import redirect_stdout
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import rehearse_concurrent_build as concurrent
import prepared_release as prepared
import module_transaction as module
import generate_module as gm
from build_cache import BUILDER, csv_inputs, fingerprint
from geobase_release import dat_verification_scope, _json_bytes
from split_publication_locks import SplitLocks, StalePreparation

life, rb, evidence_tools = concurrent.life, concurrent.rb, concurrent.evidence_tools
SOURCES = {"dlc.dat": (gm.GEOSITE_URL, ".sha256sum", "sha256"),
           "delegated-ripencc": (gm.RIPE_URL, ".md5", "md5")}
NAMES = {n for name in SOURCES for n in (name, name + ".checksum")}


def check_sources(directory):
    directory = Path(directory)
    life.journal.private_dir(directory)
    if directory.resolve() != directory or {p.name for p in directory.iterdir()} != NAMES:
        raise ValueError("Invalid module source directory")
    hashes = {}
    for name in sorted(NAMES):
        hashes[name] = life.journal.file_hash(directory / name)
        if hashes[name] is None:
            raise ValueError("Missing module source")
    for name, (_, _, algorithm) in SOURCES.items():
        gm.verify_pair(directory / name, algorithm)
    return hashes


def fetch_sources(directory):
    directory = Path(directory)
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("Expected canonical source staging path")
    life.journal.private_dir(directory.parent)
    for forbidden in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if directory == forbidden or forbidden in directory.parents:
            raise ValueError("Module source staging must be private")
    if rb.present(directory):
        raise ValueError("Choose a new module source directory")
    # Reserve both maximum payloads and checksum files before fetching.
    rb.require_space({}, "before integrated module source downloads",
                     [(directory.parent, 2 * gm.MAX_SOURCE + 8192)])
    directory.mkdir(mode=0o700)
    for name, (url, suffix, algorithm) in SOURCES.items():
        gm.fetch_pair(url, suffix, algorithm, directory / name)
    hashes = check_sources(directory)
    for name in sorted(NAMES):
        path = directory / name
        os.chmod(path, 0o400)
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
    rb.fsync_dir(directory)
    rb.fsync_dir(directory.parent)
    return hashes


def module_mark(source, config, sources):
    inputs = csv_inputs(source, config)
    inputs.update({"external/" + n: sources / n for n in NAMES})
    return fingerprint(config, "module", inputs)


def prepare_module(locks, snap, config, sources):
    locks.require("prepare")
    root = life.isolated_root(locks.config, locks.store)
    source_hashes = check_sources(sources)
    expected = module_mark(snap, config, sources)
    rb.require_space(config, "before integrated module snapshot",
                     [(root.parent, sum((sources / n).stat().st_size for n in NAMES)
                       + gm.MAX_BYTES + rb.MIB)])
    copied = snap / "module-sources"
    copied.mkdir(mode=0o700)
    for name in sorted(NAMES):
        prepared.copy_input(sources / name, copied / name)
    if check_sources(copied) != source_hashes or module_mark(snap, config, copied) != expected:
        raise ValueError("Module source snapshot mismatch")
    content = gm.render(snap / "current/country", snap / "current/data",
                        copied / "dlc.dat", copied / "delegated-ripencc")
    if not 0 < len(content) <= gm.MAX_BYTES:
        raise ValueError("Invalid rendered module size")
    stage = root.parent / "prepared-module"
    stage.mkdir(mode=0o700)
    module.write(stage / "module.txt", content, 0o400)
    seal = {"schema_version": 1, "sha256": hashlib.sha256(content).hexdigest(),
            "size_bytes": len(content), "fingerprint": expected, "sources": source_hashes}
    module.write(stage / "seal.json", _json_bytes(seal), 0o400)
    rb.fsync_dir(stage.parent)
    verify_module(locks, snap, config, sources, seal)
    return seal


def sealed_bytes(locks, seal):
    locks.require("prepare")
    stage = life.isolated_root(locks.config, locks.store).parent / "prepared-module"
    life.journal.private_dir(stage)
    if stage.resolve() != stage or {p.name for p in stage.iterdir()} != {"module.txt", "seal.json"}:
        raise ValueError("Invalid prepared module layout")
    for name in ("module.txt", "seal.json"):
        path = stage / name
        life.journal.file_hash(path)
        if path.lstat().st_mode & 0o222:
            raise ValueError("Prepared module is writable")
    if life.retention.read_json(stage / "seal.json") != seal:
        raise ValueError("Prepared module seal differs")
    content = (stage / "module.txt").read_bytes()
    if (len(content) != seal["size_bytes"] or not 0 < len(content) <= gm.MAX_BYTES or
            hashlib.sha256(content).hexdigest() != seal["sha256"]):
        raise ValueError("Prepared module bytes changed")
    return content


def verify_module(locks, snap, config, sources, seal):
    copied = snap / "module-sources"
    if (check_sources(sources) != seal["sources"] or check_sources(copied) != seal["sources"]
            or module_mark(snap, config, sources) != seal["fingerprint"]
            or module_mark(snap, config, copied) != seal["fingerprint"]):
        raise ValueError("Prepared module provenance changed")
    return sealed_bytes(locks, seal)


def exercise(config, store, fixture, source, source_config, expected, *, sources, builder=BUILDER,
             before_pair=None):
    root = life.isolated_root(config, store)
    locks = SplitLocks(config, store)
    locks.initialize()
    if not locks.enable_authority():
        raise ValueError("Expected new authority")
    workspace = root.parent / "independent-cache"
    if rb.present(workspace) or any(rb.present(p / "releases" / expected) for p in (root, store)):
        raise ValueError("Expected fresh independent workspace")
    with locks.lock("prepare"), dat_verification_scope():
        token = locks.capture()
        pin = token["pin"]
        old_module = token["module"]
        before = evidence_tools.snapshot_files(root)
        cold = evidence_tools.snapshot_files(store)
        start = time.monotonic()
        snap, converter, mark = prepared.snapshot_inputs(locks, source, source_config, builder)
        snapshot_seconds = round(time.monotonic() - start, 3)
        workspace.mkdir(mode=0o700)
        start = time.monotonic()
        built = life.run_independent_geoip(snap, source_config, workspace, builder=converter)
        build_seconds = round(time.monotonic() - start, 3)
        if (built != {"rebuilt": True, "sha256": expected} or
                life.verify_cache(snap, source_config, workspace, builder=converter) != expected):
            raise ValueError("Fresh GeoIP differs from current MaxMind")
        start = time.monotonic()
        seal = prepared.seal_release(locks, token, source_config, workspace, expected)
        geo_seal_seconds = round(time.monotonic() - start, 3)
        start = time.monotonic()
        module_seal = prepare_module(locks, snap, source_config, sources)
        module_prepare_seconds = round(time.monotonic() - start, 3)
        if evidence_tools.snapshot_files(root) != before or evidence_tools.snapshot_files(store) != cold:
            raise ValueError("Preparation modified public stores")
        # A cooperating emergency invalidates BOTH prepared artifacts.
        fallback = SplitLocks(config, store).emergency(fixture)
        if (fallback["generation"] != token["generation"] + 1 or
                fallback["fallback"]["decision"]["to"] != pin["sha256"] or
                not fallback["fallback"]["decision"]["changed"]):
            raise ValueError("Expected actual surrogate fallback")
        public_before = evidence_tools.snapshot_files(root)
        cold_before = evidence_tools.snapshot_files(store)
        staged_before = evidence_tools.snapshot_files(root.parent / "prepared-release")
        mod_before = evidence_tools.snapshot_files(root.parent / "prepared-module")
        for operation in (lambda: prepared.publish_sealed(locks, token, seal, source_config, workspace),
                          lambda: module.publish(locks, sealed_bytes(locks, module_seal))):
            try:
                locks.commit(token, operation)
            except StalePreparation:
                pass
            else:
                raise ValueError("Stale integrated preparation committed")
        if (evidence_tools.snapshot_files(root) != public_before or
                evidence_tools.snapshot_files(store) != cold_before or
                evidence_tools.snapshot_files(root.parent / "prepared-release") != staged_before or
                evidence_tools.snapshot_files(root.parent / "prepared-module") != mod_before):
            raise ValueError("Stale commit modified stores")
        fresh = locks.capture()
        if fresh["pin"] != pin or fresh["module"] != old_module:
            raise ValueError("Prepared base changed")
        if (prepared.mark(source, source_config, builder) != mark or
                prepared.mark(snap, source_config, converter) != mark or
                life.verify_cache(snap, source_config, workspace, builder=converter) != expected):
            raise ValueError("Prepared GeoIP provenance changed")
        prepared.check_seal(locks, fresh, seal)
        verify_module(locks, snap, source_config, sources, module_seal)
        if before_pair is not None:
            before_pair(locks, fresh, seal, module_seal, mark, fallback)
        start = time.monotonic()
        geo_commit = locks.commit(fresh, lambda: prepared.publish_sealed(
            locks, fresh, seal, source_config, workspace))
        geo_commit_seconds = round(time.monotonic() - start, 3)
        next_token = locks.capture()
        if (next_token["generation"] != geo_commit["generation"] or
                next_token["pin"]["sha256"] != expected or next_token["module"] != old_module):
            raise ValueError("Integrated state changed before module commit")
        verify_module(locks, snap, source_config, sources, module_seal)
        start = time.monotonic()
        module_commit = locks.commit(next_token, lambda: module.publish(
            locks, sealed_bytes(locks, module_seal)))
        module_commit_seconds = round(time.monotonic() - start, 3)
        final = evidence_tools.snapshot_files(root)
        repeat = locks.commit(locks.capture(), lambda: module.publish(
            locks, sealed_bytes(locks, module_seal)))
        if repeat["result"]["changed"] or evidence_tools.snapshot_files(root) != final:
            raise ValueError("Repeated module changed publication")
        verify_module(locks, snap, source_config, sources, module_seal)
    audit = life.audit(config, store, snap, source_config, builder=converter)
    if (audit["active"] != expected or audit["pin"] != expected or
            module.coherent(locks, root)[0] != module_seal["sha256"] or
            rb.output_snapshot(config, "module")["module.txt"] != module_seal["sha256"] or
            prepared.mark(source, source_config, builder) != mark or
            prepared.mark(snap, source_config, converter) != mark or
            any(life.mode.hashes(p / "releases" / expected) != seal["files"] for p in (root, store)) or
            any(life.mode.hashes(p / "releases" / pin["sha256"]) != pin["files"] for p in (root, store)) or
            not (root / "module-releases" / old_module["module.txt"]).is_dir() or
            module.module_pending(root) or prepared.pending(locks)):
        raise ValueError("Integrated final audit failed")
    module.release(root, old_module["module.txt"])
    return {"scenario": "integrated-preparation", "old": pin["sha256"], "new": expected,
            "old_module": old_module["module.txt"], "new_module": module_seal["sha256"],
            "module_seal": module_seal, "geoip_fingerprint": mark,
            "snapshot_seconds": snapshot_seconds, "build_seconds": build_seconds,
            "geo_seal_seconds": geo_seal_seconds, "module_prepare_seconds": module_prepare_seconds,
            "geo_commit_seconds": geo_commit_seconds, "module_commit_seconds": module_commit_seconds,
            "build": built, "fallback": fallback, "geo_commit": geo_commit, "module_commit": module_commit,
            "repeat_module": repeat, "audit": audit, "stale_rejected": 2,
            "prepared_before_publication": True, "old_preserved": True,
            "module_rendered": True, "sources_verified": True,
            "separate_transactions": True, "promotion_authorized": False}


def rehearsal(config, source, evidence, parent, sources, *, builder=BUILDER):
    before = check_sources(sources)
    def run(*args, **kwargs):
        return exercise(*args, sources=sources, **kwargs)
    result = concurrent.rehearsal(config, source, evidence, parent, builder=builder, exercise_fn=run)
    if check_sources(sources) != before:
        raise ValueError("External source evidence changed")
    result["scope"] = "isolated-integrated-preparation"
    result["module_sources_unchanged"] = True
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch-sources", type=Path)
    parser.add_argument("--module-sources", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.fetch_sources is not None:
        if args.module_sources or args.evidence:
            parser.error("Use fetch mode separately")
        with redirect_stdout(sys.stderr):
            report = fetch_sources(args.fetch_sources)
    else:
        if not args.module_sources or not args.evidence:
            parser.error("Require module sources and evidence")
        source = Path("/opt/maxmind-updater")
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                report = rehearsal(config, source, args.evidence, Path("/root"), args.module_sources)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
