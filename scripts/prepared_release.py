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


def publish_sealed(locks, token, seal, source_config, workspace):
    """Only import under the generation fence. No CSV reads or build here.

    A killed import can leave an unreferenced hot/cold copy. This prototype
    rejects existing destinations and requires a separate restart protocol.
    """
    locks.require("prepare", "publication")
    root = life.isolated_root(locks.config, locks.store)
    stage = check_seal(locks, token, seal)
    digest = seal["digest"]
    targets = [(stage / "hot", root / "releases" / digest),
               (stage / "cold", locks.store / "releases" / digest)]
    for src, dst in targets:
        if (rb.present(dst) or not rb.directory(dst.parent) or
                src.stat().st_dev != dst.parent.stat().st_dev):
            raise ValueError("Prepared import requires absent same-filesystem target")
    # All checks before either rename; cooperating writers hold publication lock.
    start = time.monotonic()
    for src, dst in targets:
        os.rename(src, dst)
        rb.fsync_dir(dst.parent)
        rb.fsync_dir(stage)
    imported = round(time.monotonic() - start, 6)
    result = life.handoff.handoff(locks.config, locks.store, source_config, workspace, digest)
    return {**result, "import_seconds": imported, "prepared_import": True}
