"""Private prepared-release rehearsal; cooperative writers, no production authority."""
from copy import deepcopy
import os
from pathlib import Path
import shutil
import stat
import time

import isolated_publication_lifecycle as life
from build_cache import csv_inputs, geoip_inputs, fingerprint, BUILDER
from geobase_release import _json_bytes, validate_build, dat_verification_scope
from split_publication_locks import StalePreparation

rb, mode, journal = life.rb, life.mode, life.journal


def mark(source, config, builder):
    inputs = geoip_inputs(source, config)
    inputs["builder"] = Path(builder)
    return fingerprint(config, "geoip", inputs)


def copy_input(src, dst, *, executable=False):
    if not src.is_file():
        raise ValueError("Missing preparation input")
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with src.open("rb") as inp, dst.open("xb") as out:
        shutil.copyfileobj(inp, out)
        os.fchmod(out.fileno(), 0o500 if executable else 0o400)
        out.flush()
        os.fsync(out.fileno())
    rb.fsync_dir(dst.parent)


def snapshot_inputs(locks, source, source_config, builder=BUILDER):
    locks.require("prepare")
    root = life.isolated_root(locks.config, locks.store)
    source = Path(source).resolve()
    snapshot = root.parent / "prepared-inputs"
    if rb.present(snapshot):
        raise ValueError("Preparation snapshot already exists")
    inputs = csv_inputs(source, source_config)
    expected = mark(source, source_config, builder)
    rb.require_space(source_config, "before prepared input snapshot", [(root.parent,
        sum(p.stat().st_size for p in inputs.values()) + Path(builder).stat().st_size + rb.MIB)])
    snapshot.mkdir(mode=0o700)
    for path in inputs.values():
        copy_input(path, snapshot / path.relative_to(source))
    converter = snapshot / "converter"
    copy_input(Path(builder), converter, executable=True)
    for folder in sorted((p for p in snapshot.rglob("*") if p.is_dir()),
                         key=lambda p: len(p.parts), reverse=True):
        rb.fsync_dir(folder)
    rb.fsync_dir(snapshot)
    rb.fsync_dir(snapshot.parent)
    if mark(snapshot, source_config, converter) != expected or mark(source, source_config, builder) != expected:
        raise ValueError("Preparation input snapshot mismatch")
    return snapshot, converter, expected


def seal_release(locks, token, source_config, workspace, digest):
    locks.require("prepare")
    root = life.isolated_root(locks.config, locks.store)
    if workspace != root.parent / "independent-cache":
        raise ValueError("Expected private independent workspace")
    if digest == token["pin"]["sha256"]:
        raise ValueError("Expected distinct prepared release")
    stage = root.parent / "prepared-release"
    if rb.present(stage):
        raise ValueError("Preparation stage already exists")
    local = life.independent_config(source_config, workspace)
    src, _ = rb.release(workspace / "geobase", digest, local)
    previous_path, previous = rb.release(locks.store, token["pin"]["sha256"], locks.config)
    if mode.hashes(previous_path) != token["pin"]["files"]:
        raise ValueError("Previous pin changed during preparation")
    validate_build(src / "geoip.dat", locks.config, src / "report.json", previous)
    hashes = mode.hashes(src)
    rb.require_space(locks.config, "before prepared release copies", [(root.parent,
        2 * sum((src / n).stat().st_size for n in rb.GEO_FILES) + rb.MIB)])
    stage.mkdir(mode=0o700)
    for side in ("hot", "cold"):
        target = stage / side
        rb.copy_release(src, target, rb.GEO_FILES)
        for name in rb.GEO_FILES:
            path = target / name
            os.chmod(path, 0o400)
            with path.open("rb") as handle:
                os.fsync(handle.fileno())
        if mode.hashes(target) != hashes:
            raise ValueError("Prepared copy differs")
        rb.fsync_dir(target)
    seal = {"schema_version": 1, "digest": digest, "previous_pin": deepcopy(token["pin"]),
            "files": hashes}
    with (stage / "seal.json").open("xb") as handle:
        os.fchmod(handle.fileno(), 0o400)
        handle.write(_json_bytes(seal))
        handle.flush()
        os.fsync(handle.fileno())
    rb.fsync_dir(stage)
    rb.fsync_dir(stage.parent)
    return seal


def check_seal(locks, token, seal):
    locks.require("prepare")
    root = life.isolated_root(locks.config, locks.store)
    stage = root.parent / "prepared-release"
    journal.private_dir(stage)
    if (set(seal) != {"schema_version", "digest", "previous_pin", "files"} or
            seal["schema_version"] != 1 or seal["previous_pin"] != token["pin"] or
            not rb.DIGEST.fullmatch(seal["digest"])):
        raise ValueError("Prepared seal does not match previous pin")
    journal.file_hash(stage / "seal.json")
    if life.retention.read_json(stage / "seal.json") != seal:
        raise ValueError("Prepared seal differs")
    for side in ("hot", "cold"):
        folder = stage / side
        if not rb.directory(folder) or folder.resolve() != folder:
            raise ValueError("Unsafe prepared directory")
        if mode.hashes(folder) != seal["files"]:
            raise ValueError("Prepared release bytes changed")
        for name in rb.GEO_FILES:
            if (folder / name).lstat().st_mode & 0o222:
                raise ValueError("Prepared file is writable")
    return stage


INTENT = ".prepared-import.json"
PREP = ".prepared-import.preparing"


def pending(locks):
    return any(rb.present(locks.directory / name) for name in (INTENT, PREP))


def assert_clear(locks):
    if pending(locks):
        raise ValueError("Unresolved prepared import; emergency recovery required")


def paths_for(locks, digest):
    root = life.isolated_root(locks.config, locks.store)
    stage = root.parent / "prepared-release"
    journal.private_dir(stage)
    return stage, [(stage / "hot", root / "releases" / digest),
                   (stage / "cold", locks.store / "releases" / digest)]


def validate_record(locks, record):
    root = life.isolated_root(locks.config, locks.store)
    if (set(record) != {"schema_version", "generation", "seal", "module", "geoip"} or
            type(record["schema_version"]) is not int or record["schema_version"] != 1 or
            type(record["generation"]) is not int or
            not 0 < record["generation"] <= locks.read_generation()):
        raise ValueError("Invalid prepared import intent")
    seal = record["seal"]
    if (not isinstance(seal, dict) or set(seal) != {"schema_version", "digest", "previous_pin", "files"} or
            type(seal["schema_version"]) is not int or seal["schema_version"] != 1 or
            not isinstance(seal["digest"], str) or not rb.DIGEST.fullmatch(seal["digest"]) or
            not isinstance(seal["files"], dict) or set(seal["files"]) != rb.GEO_FILES or
            any(not isinstance(v, str) or not rb.DIGEST.fullmatch(v) for v in seal["files"].values()) or
            seal["files"]["geoip.dat"] != seal["digest"]):
        raise ValueError("Invalid prepared import seal")
    old = seal["previous_pin"]
    life.handoff.verify_pin(locks.config, root, locks.store, old)
    if old["sha256"] == seal["digest"] or record["geoip"].get("geoip.dat") != old["sha256"]:
        raise ValueError("Prepared import old endpoint mismatch")
    if rb.output_snapshot(locks.config, "module") != record["module"]:
        raise ValueError("Prepared import module changed")
    stage, targets = paths_for(locks, seal["digest"])
    journal.file_hash(stage / "seal.json")
    if life.retention.read_json(stage / "seal.json") != seal:
        raise ValueError("Prepared import seal changed")
    locations = []
    for src, dst in targets:
        if rb.present(src) == rb.present(dst):
            raise ValueError("Prepared copy missing or duplicated")
        folder = src if rb.present(src) else dst
        if folder.resolve() != folder or mode.hashes(folder) != seal["files"]:
            raise ValueError("Prepared copy changed")
        if any((folder / n).lstat().st_mode & 0o222 for n in rb.GEO_FILES):
            raise ValueError("Prepared copy writable")
        locations.append(folder)
    return stage, targets, locations


def move(src, dst):
    from publication_authority import guard_store_path
    guard_store_path(src)
    guard_store_path(dst)
    if rb.present(dst) or src.stat().st_dev != dst.parent.stat().st_dev:
        raise ValueError("Unsafe prepared rename")
    os.rename(src, dst)
    rb.fsync_dir(dst.parent)
    rb.fsync_dir(src.parent)


@dat_verification_scope()
def recover(locks, *, checkpoint=lambda _: None):
    """Publication lock only. Never resumes an uncommitted publication."""
    locks.require("publication")
    root = life.isolated_root(locks.config, locks.store)
    from publication_authority import require
    require(root)
    path, prep = locks.directory / INTENT, locks.directory / PREP
    if not pending(locks):
        return None
    if life.retention.deletion_pending(root):
        raise ValueError("Prepared import conflicts with retention")
    if rb.present(prep):
        if rb.present(path) or life.retention.handoff_pending(root) or life.handoff.phases(root):
            raise ValueError("Conflicting prepared import preparation")
        # No import occurs before the intent rename. Even a torn PREP is
        # only scratch; verify the coherent old endpoint and staged copies.
        journal.file_hash(prep)
        pin = life.baseline.inspect(locks.config, locks.store)
        life.handoff.verify_pin(locks.config, root, locks.store, pin)
        geo = rb.output_snapshot(locks.config, "geoip")
        stage = root.parent / "prepared-release"
        journal.private_dir(stage)
        journal.file_hash(stage / "seal.json")
        seal = life.retention.read_json(stage / "seal.json")
        record = {"schema_version": 1, "generation": locks.read_generation(),
                  "seal": seal, "geoip": geo, "module": rb.output_snapshot(locks.config, "module")}
        _, targets, locations = validate_record(locks, record)
        if pin != seal["previous_pin"] or any(loc != src for loc, (src, _) in zip(locations, targets)):
            raise ValueError("Prepared scratch has unexpected imported copy")
        prep.unlink()
        rb.fsync_dir(locks.directory)
        return {"action": "discard-preparing", "sha256": pin["sha256"]}
    journal.file_hash(path)
    record = life.retention.read_json(path)
    stage, targets, locations = validate_record(locks, record)
    seal = record["seal"]
    old = seal["previous_pin"]
    new = {"schema_version": 1, "sha256": seal["digest"], "files": seal["files"]}
    hand = life.handoff
    phases = hand.phases(root)
    if life.retention.handoff_pending(root):
        if any(loc != dst for loc, (_, dst) in zip(locations, targets)):
            raise ValueError("Nested handoff before complete import")
        if rb.present(root / hand.INTENT):
            nested = hand.read_intent(locks.config, root, locks.store)
            if nested != {"schema_version": 1, "old": old, "new": new, "module": record["module"]}:
                raise ValueError("Nested handoff differs from prepared intent")
        elif not rb.present(root / hand.PREP):
            raise ValueError("Unexpected nested handoff state")
        hand.recover(locks.config, locks.store)
    elif phases:
        raise ValueError("Unrelated publication journal during prepared import")
    active = rb.output_snapshot(locks.config, "geoip")
    pin = life.baseline.inspect(locks.config, locks.store)
    if active["geoip.dat"] == old["sha256"] and pin == old:
        if active != record["geoip"]:
            raise ValueError("Prepared rollback endpoints changed")
        for (src, dst), loc in zip(targets, locations):
            if loc == dst:
                move(dst, src)
                checkpoint("rollback-" + src.name)
        action = "rollback"
    elif active["geoip.dat"] == new["sha256"] and pin == new:
        if any(loc != dst for loc, (_, dst) in zip(locations, targets)):
            raise ValueError("Committed prepared release incomplete")
        life.handoff.verify_pin(locks.config, root, locks.store, new)
        action = "roll-forward"
    else:
        raise ValueError("Unrecognized prepared import endpoint")
    checkpoint("recovery-before-cleanup")
    path.unlink()
    rb.fsync_dir(locks.directory)
    return {"action": action, "sha256": pin["sha256"]}


def publish_sealed(locks, token, seal, source_config, workspace, *, checkpoint=lambda _: None):
    """Import under generation fence, with persistent in-flight release lease."""
    locks.require("prepare", "publication")
    assert_clear(locks)
    root = life.isolated_root(locks.config, locks.store)
    from publication_authority import require
    require(root)
    stage = check_seal(locks, token, seal)
    digest = seal["digest"]
    _, targets = paths_for(locks, digest)
    for src, dst in targets:
        if (rb.present(dst) or not rb.directory(dst.parent) or
                src.stat().st_dev != dst.parent.stat().st_dev):
            raise ValueError("Prepared import requires absent same-filesystem target")
    if (locks.read_generation() != token["generation"] + 1 or
            token["geoip"]["geoip.dat"] != token["pin"]["sha256"] or
            life.baseline.inspect(locks.config, locks.store) != token["pin"] or
            any(rb.output_snapshot(locks.config, k) != token[k] for k in ("geoip", "module"))):
        raise ValueError("Prepared import requires fenced active pinned MaxMind")
    record = {"schema_version": 1, "generation": locks.read_generation(),
              "seal": seal, "geoip": token["geoip"], "module": token["module"]}
    prep, path = locks.directory / PREP, locks.directory / INTENT
    life.handoff.write_stage(prep, record)
    checkpoint("import-preparing")
    os.rename(prep, path)
    rb.fsync_dir(locks.directory)
    checkpoint("import-intent")
    start = time.monotonic()
    for src, dst in targets:
        move(src, dst)
        checkpoint(src.name + "-imported")
    imported = round(time.monotonic() - start, 6)
    result = life.handoff.handoff(locks.config, locks.store, source_config, workspace, digest,
                                  checkpoint=checkpoint)
    checkpoint("handoff-complete")
    outcome = recover(locks)
    if outcome != {"action": "roll-forward", "sha256": digest}:
        raise ValueError("Prepared import did not commit")
    return {**result, "import_seconds": imported, "prepared_import": True}
