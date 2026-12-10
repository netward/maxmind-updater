"""Durable module transaction on an enrolled isolated publication root.

Immutable releases are imported before intent commit. Only the flat pointer
decides rollback/roll-forward. All callers cooperate under the coordinator.
"""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import stat

import isolated_publication_lifecycle as life
from geobase_release import _json_bytes
from publication_authority import (marker, require, assert_module_clear, module_pending,
    MODULE_IMPORT as IMPORT, MODULE_PREP as PREP, MODULE_INTENT as INTENT,
    MODULE_APPLY as APPLY)

rb, journal, retention = life.rb, life.journal, life.retention
NAMES = ("module.txt", "module.txt.sha256", "module-latest.json")
FILES = ("module.txt", "module.txt.sha256", "manifest.json")


def root_for(locks):
    locks.require("publication")
    root = life.isolated_root(locks.config, locks.store)
    if marker(root) is None:
        raise ValueError("Module transaction requires enrolled root")
    require(root, module_recovery=True)
    from prepared_release import pending
    if pending(locks) or retention.handoff_pending(root) or retention.deletion_pending(root) or life.handoff.phases(root):
        raise ValueError("Module publication conflicts with another transaction")
    return root


def write(path, data, mode=0o644):
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    rb.fsync_dir(path.parent)


def release(root, digest):
    if not isinstance(digest, str) or not rb.DIGEST.fullmatch(digest):
        raise ValueError("Invalid module digest")
    parent = root / "module-releases"
    path = parent / digest
    for folder in (parent, path):
        st = folder.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
                or folder.resolve() != folder or st.st_mode & 0o022):
            raise ValueError("Unsafe module release directory")
    if set(p.name for p in path.iterdir()) != set(FILES):
        raise ValueError("Invalid module release layout")
    hashes = {name: journal.file_hash(path / name) for name in FILES}
    manifest = retention.validate_manifest(path / "manifest.json", "module-releases",
                                           "module.txt", "module", digest)
    if (hashes["module.txt"] != digest or
            (path / "module.txt").stat().st_size != manifest["size_bytes"] or
            (path / "module.txt.sha256").read_bytes() != (digest + "\n").encode("ascii")):
        raise ValueError("Invalid immutable module bytes")
    return path, dict(zip(NAMES, (hashes[n] for n in FILES)))


def flat(root):
    return {name: journal.file_hash(root / name) for name in NAMES}


def coherent(locks, root):
    digest = rb.output_snapshot(locks.config, "module")["module.txt"]
    _, hashes = release(root, digest)
    if flat(root) != hashes:
        raise ValueError("Module flat endpoints differ from immutable bytes")
    return digest, hashes


def scratch_entries(root):
    path = root / IMPORT
    if not rb.present(path):
        return []
    journal.private_dir(path)
    entries = list(path.iterdir())
    if any(p.name not in FILES for p in entries):
        raise ValueError("Unexpected module import scratch")
    for p in entries:
        journal.file_hash(p)
    return entries


def clean_scratch(root):
    if rb.present(root / IMPORT):
        for p in scratch_entries(root):
            p.unlink()
            rb.fsync_dir(root / IMPORT)
        (root / IMPORT).rmdir()
        rb.fsync_dir(root)
    if rb.present(root / PREP):
        journal.file_hash(root / PREP)
        (root / PREP).unlink()
        rb.fsync_dir(root)


def load(locks, root):
    journal.file_hash(root / INTENT)
    record = retention.read_json(root / INTENT)
    if (set(record) != {"schema_version", "generation", "old", "new", "files"} or
            type(record["schema_version"]) is not int or record["schema_version"] != 1 or
            type(record["generation"]) is not int or
            not 0 < record["generation"] <= locks.read_generation() or
            record["old"] == record["new"] or
            not isinstance(record["files"], dict) or set(record["files"]) != {"old", "new"}):
        raise ValueError("Invalid module intent")
    endpoints = {}
    for side in ("old", "new"):
        path, hashes = release(root, record[side])
        if hashes != record["files"][side]:
            raise ValueError("Module intent immutable hashes differ")
        endpoints[side] = path
    actual = flat(root)
    for name in NAMES:
        if actual[name] not in (record["files"]["old"][name], record["files"]["new"][name]):
            raise ValueError("Unrecognized module endpoint bytes")
    if record["files"]["old"][NAMES[-1]] == record["files"]["new"][NAMES[-1]]:
        raise ValueError("Ambiguous module commit pointer")
    return record, endpoints, actual


def apply(root, source, hashes, checkpoint):
    scratch = root / APPLY
    if rb.present(scratch):
        journal.file_hash(scratch)
        scratch.unlink()
        rb.fsync_dir(root)
    for name, file in zip(NAMES, FILES):
        if journal.file_hash(root / name) == hashes[name]:
            continue
        write(scratch, (source / file).read_bytes())
        if journal.file_hash(scratch) != hashes[name]:
            raise ValueError("Module apply scratch differs")
        os.replace(scratch, root / name)
        rb.fsync_dir(root)
        checkpoint(name)


def finish(locks, root, side, record, endpoints, checkpoint):
    apply(root, endpoints[side], record["files"][side], checkpoint)
    digest, hashes = coherent(locks, root)
    if digest != record[side] or hashes != record["files"][side]:
        raise ValueError("Module recovery postcondition failed")
    checkpoint("before-cleanup")
    (root / INTENT).unlink()
    rb.fsync_dir(root)
    return digest


def recover(locks, *, checkpoint=lambda _: None):
    locks.require("publication")
    root = life.isolated_root(locks.config, locks.store)
    if not module_pending(root):
        return None
    root = root_for(locks)
    if rb.present(root / INTENT):
        if rb.present(root / PREP) or rb.present(root / IMPORT):
            raise ValueError("Conflicting module transaction phases")
        record, endpoints, actual = load(locks, root)
        side = "new" if actual[NAMES[-1]] == record["files"]["new"][NAMES[-1]] else "old"
        digest = finish(locks, root, side, record, endpoints, checkpoint)
        return {"action": "roll-forward" if side == "new" else "rollback", "sha256": digest}
    if rb.present(root / APPLY):
        raise ValueError("Module apply without intent")
    if rb.present(root / IMPORT) and rb.present(root / PREP):
        raise ValueError("Conflicting module preparation phases")
    # Before intent commit no flat endpoint has changed. Partial scratch is
    # disposable only after verifying the complete current publication.
    digest, _ = coherent(locks, root)
    scratch_entries(root)
    if rb.present(root / PREP):
        journal.file_hash(root / PREP)
    clean_scratch(root)
    return {"action": "discard-preparing", "sha256": digest}


def publish(locks, content, *, checkpoint=lambda _: None):
    locks.require("prepare", "publication")
    root = root_for(locks)
    assert_module_clear(root)
    if not isinstance(content, bytes) or not content:
        raise ValueError("Module requires nonempty prepared bytes")
    old, old_hashes = coherent(locks, root)
    digest = hashlib.sha256(content).hexdigest()
    if old == digest:
        return {"old": old, "new": digest, "changed": False}
    dest = root / "module-releases" / digest
    rb.require_space(locks.config, "before durable module publication",
                     [(root, 2 * len(content) + 2 * rb.MIB)])
    if not rb.present(dest):
        stage = root / IMPORT
        stage.mkdir(mode=0o700)
        rb.fsync_dir(root)
        manifest = {"schema_version": 1, "version": digest, "sha256": digest,
                    "size_bytes": len(content), "published_at": datetime.now(timezone.utc).isoformat(),
                    "files": {"module": f"module-releases/{digest}/module.txt",
                              "sha256": f"module-releases/{digest}/module.txt.sha256"}}
        write(stage / FILES[0], content)
        checkpoint("import-partial")
        write(stage / FILES[1], (digest + "\n").encode("ascii"))
        write(stage / FILES[2], _json_bytes(manifest))
        os.rename(stage, dest)
        rb.fsync_dir(dest.parent)
        rb.fsync_dir(root)
    _, new_hashes = release(root, digest)
    record = {"schema_version": 1, "generation": locks.read_generation(),
              "old": old, "new": digest, "files": {"old": old_hashes, "new": new_hashes}}
    write(root / PREP, _json_bytes(record), 0o600)
    checkpoint("intent-preparing")
    os.rename(root / PREP, root / INTENT)
    rb.fsync_dir(root)
    checkpoint("intent-committed")
    record, endpoints, _ = load(locks, root)
    finish(locks, root, "new", record, endpoints, checkpoint)
    return {"old": old, "new": digest, "changed": True}
