#!/usr/bin/env python3
"""Crash-recovery rehearsal, confined to a newly copied private MaxMind store."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import signal
import stat
import sys
import time
import traceback

import rehearse_public_rollback as rb
from geobase_release import _atomic_copy, _atomic_write, _json_bytes, sha256
from release_retention import DIGEST, read_json, present, assert_no_deletion, assert_no_handoff

NAMES = ("geoip.dat.bak", *rb.FLAT_GEO)
PENDING = ".publication-txn"
PREPARING = ".publication-preparing"
DONE = ".publication-done"


def file_hash(path):
    if not present(path):
        return None
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid():
        raise ValueError(f"Unsafe journal/endpoint file: {path}")
    return sha256(path)


def private_dir(path):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError(f"Unsafe private directory: {path}")


def root_for(config):
    root = rb.root_for(config)
    private_dir(root)
    private_dir(root.parent)
    if root.resolve() != root or root.name != "geobase":
        raise ValueError("Expected real private geobase directory")
    return root


def reject_orphans(root):
    for name in (PREPARING, DONE):
        if present(root / name):
            raise ValueError(f"Unfinished preparation/cleanup; inspect {root / name}")


def orphan_entries(path, phase):
    """Check all scratch entries before any unlink; never follow links."""
    private_dir(path)
    allowed = {"intent.json", "apply"} | {
        f"{side}-{index}" for side in ("old", "new") for index in range(len(NAMES))}
    entries = sorted(path.iterdir(), key=lambda p: (p.name == "intent.json", p.name))
    for entry in entries:
        atomic = re.fullmatch(r"\.(?:intent\.json|(?:old|new)-[0-4])\.[a-z0-9_]{8}", entry.name)
        if entry.name not in allowed and not (phase == PREPARING and atomic):
            raise ValueError(f"Unexpected orphan entry: {entry}")
        if phase == PREPARING and entry.name == "apply":
            raise ValueError("Unexpected apply scratch during preparation")
        file_hash(entry)
    return entries


def discard_orphan(root, phase, checkpoint=lambda _: None):
    path = root / phase
    entries = orphan_entries(path, phase)
    for index, entry in enumerate(entries):
        entry.unlink()
        rb.fsync_dir(path)
        if index == 0:
            checkpoint("done-partial" if phase == DONE else "preparing-cleanup-partial")
    path.rmdir()
    rb.fsync_dir(root)


def verify_orphan(config, root, phase):
    """Phase names are trusted only in an exclusively owned private root.

    PREPARING precedes any endpoint mutation; DONE follows full verification.
    A surviving intent must match the complete coherent endpoint state.
    If no intent remains, a verified active immutable release and its flat
    endpoints suffice for scratch cleanup, not for changing publication.
    """
    path = root / phase
    orphan_entries(path, phase)
    digest = rb.output_snapshot(config, "geoip")["geoip.dat"]
    rb.release(root, digest, config)
    actual = {name: file_hash(root / name) for name in NAMES}
    if present(path / "intent.json"):
        intent = read_json(path / "intent.json")
        if (set(intent) != {"schema_version", "old", "new", "files"} or
                type(intent["schema_version"]) is not int or intent["schema_version"] != 1 or
                any(not isinstance(intent[k], str) or not DIGEST.fullmatch(intent[k])
                    for k in ("old", "new")) or intent["old"] == intent["new"] or
                not isinstance(intent["files"], dict) or set(intent["files"]) != set(NAMES)):
            raise ValueError("Invalid orphan intent")
        side = "old" if digest == intent["old"] else "new" if digest == intent["new"] else None
        if side is None or (phase == PREPARING and side != "old"):
            raise ValueError("Orphan phase does not match active release")
        for index, name in enumerate(NAMES):
            record = intent["files"][name]
            if not isinstance(record, dict) or set(record) != {"old", "new"}:
                raise ValueError("Invalid orphan endpoint record")
            for key, value in record.items():
                if value is None and key == "old" and index == 0:
                    continue
                if not isinstance(value, str) or not DIGEST.fullmatch(value):
                    raise ValueError("Invalid orphan endpoint hash")
            if actual[name] != record[side]:
                raise ValueError("Orphan endpoint differs from intent")
        records = intent["files"]
        if (records["geoip.dat"]["old"] != intent["old"] or
                records["geoip.dat"]["new"] != intent["new"] or
                records["geoip.dat.bak"]["new"] != intent["old"]):
            raise ValueError("Orphan intent release linkage mismatch")
    return digest


def cleanup(root, checkpoint=lambda _: None):
    os.rename(root / PENDING, root / DONE)
    rb.fsync_dir(root)
    checkpoint("done-renamed")
    discard_orphan(root, DONE, checkpoint)


def load(root):
    reject_orphans(root)
    txn = root / PENDING
    private_dir(txn)
    path = txn / "intent.json"
    file_hash(path)
    intent = read_json(path)
    if set(intent) != {"schema_version", "old", "new", "files"} or type(intent["schema_version"]) is not int or intent["schema_version"] != 1:
        raise ValueError("Invalid intent schema")
    old, new = intent["old"], intent["new"]
    if any(not isinstance(d, str) or not DIGEST.fullmatch(d) for d in (old, new)) or old == new:
        raise ValueError("Invalid release digests")
    records = intent["files"]
    if not isinstance(records, dict) or set(records) != set(NAMES):
        raise ValueError("Invalid journal endpoints")
    expected = {"intent.json"}
    for index, name in enumerate(NAMES):
        record = records[name]
        if not isinstance(record, dict) or set(record) != {"old", "new"}:
            raise ValueError("Invalid journal record")
        for side in ("old", "new"):
            digest = record[side]
            if digest is None and side == "old" and index == 0:
                continue
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                raise ValueError("Invalid endpoint hash")
            entry = f"{side}-{index}"
            expected.add(entry)
            if file_hash(txn / entry) != digest:
                raise ValueError("Journal payload hash mismatch")
        if file_hash(root / name) not in (record["old"], record["new"]):
            raise ValueError(f"Unrecognized endpoint state: {name}")
    entries = {p.name for p in txn.iterdir()}
    if not expected <= entries or entries - expected - {"apply"}:
        raise ValueError("Unexpected journal contents")
    if "apply" in entries:
        file_hash(txn / "apply")  # interrupted copy, never trusted as input
    if records["geoip.dat"]["old"] != old or records["geoip.dat"]["new"] != new or records["geoip.dat.bak"]["new"] != old:
        raise ValueError("Journal release linkage mismatch")
    for side, digest in (("old", old), ("new", new)):
        release = root / "releases" / digest
        if not rb.directory(release.parent) or not rb.directory(release):
            raise ValueError("Unsafe release directory")
        if {p.name for p in release.iterdir()} != rb.GEO_FILES:
            raise ValueError("Unexpected immutable release contents")
        for name in rb.GEO_FILES:
            if file_hash(release / name) is None:
                raise ValueError("Missing immutable release file")
        manifest = rb.validate_manifest(release / "manifest.json", "releases", "geoip.dat", "geoip", digest)
        if file_hash(release / "geoip.dat") != digest or (release / "geoip.dat").stat().st_size != manifest["size_bytes"]:
            raise ValueError("Release payload mismatch")
        if read_json(txn / f"{side}-4") != manifest or read_json(txn / f"{side}-3") != {"file": "geoip.dat", "sha256": digest, "updated_at": manifest["published_at"]}:
            raise ValueError("Journal manifest/version mismatch")
        if (txn / f"{side}-2").read_bytes() != (digest + "\n").encode("ascii") or file_hash(release / "geoip.dat.sha256") != records["geoip.dat.sha256"][side]:
            raise ValueError("Journal checksum mismatch")
    return intent


def apply(root, intent, side, checkpoint):
    txn = root / PENDING
    temp = txn / "apply"
    if present(temp):
        file_hash(temp)
        temp.unlink()
        rb.fsync_dir(txn)
    for index, name in enumerate(NAMES):
        expected = intent["files"][name][side]
        dest = root / name
        if file_hash(dest) != expected:
            if expected is None:
                dest.unlink()
            else:
                # A fixed scratch file is disposable; the journal snapshots are
                # never consumed, so repeated recovery can survive another kill.
                with (txn / f"{side}-{index}").open("rb") as src, temp.open("xb") as out:
                    shutil.copyfileobj(src, out)
                    os.fchmod(out.fileno(), 0o644)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temp, dest)
                rb.fsync_dir(txn)
            rb.fsync_dir(root)
        checkpoint(name)
    if any(file_hash(root / n) != intent["files"][n][side] for n in NAMES):
        raise ValueError("Endpoint verification failed")


def verify(config, root, intent, side):
    if rb.output_snapshot(config, "geoip")["geoip.dat"] != intent[side]:
        raise ValueError("Publication verification failed")
    if any(file_hash(root / n) != intent["files"][n][side] for n in NAMES):
        raise ValueError("Publication differs from journal")


def recover(config, checkpoint=lambda _: None, *, _handoff=False):
    root = root_for(config)
    from publication_authority import require
    require(root)
    if not _handoff:
        assert_no_handoff(root)
    phases = [name for name in (PREPARING, PENDING, DONE) if present(root / name)]
    if len(phases) > 1:
        raise ValueError("Conflicting publication journal phases")
    if phases and phases[0] != PENDING:
        phase = phases[0]
        digest = verify_orphan(config, root, phase)
        discard_orphan(root, phase, checkpoint)
        return {"action": "discard-preparing" if phase == PREPARING else "finish-cleanup",
                "sha256": digest}
    if not phases:
        return {"action": "none", "sha256": rb.output_snapshot(config, "geoip")["geoip.dat"]}
    intent = load(root)
    pointer = file_hash(root / "latest.json")
    side = "new" if pointer == intent["files"]["latest.json"]["new"] else "old"
    apply(root, intent, side, checkpoint)
    verify(config, root, intent, side)
    cleanup(root, checkpoint)
    return {"action": "roll-forward" if side == "new" else "rollback", "sha256": intent[side]}


def switch(config, digest, checkpoint=lambda _: None, *, _handoff=False):
    root = root_for(config)
    from publication_authority import require
    require(root)
    if not _handoff:
        assert_no_handoff(root)
    assert_no_deletion(root)
    reject_orphans(root)
    if present(root / PENDING):
        raise ValueError("Pending transaction; recover before switching")
    previous = rb.output_snapshot(config, "geoip")["geoip.dat"]
    target, manifest = rb.release(root, digest, config)
    if digest == previous:
        return {"from": previous, "to": digest, "changed": False}
    rb.release(root, previous, config)
    sources = (root / "geoip.dat", target / "geoip.dat", target / "geoip.dat.sha256",
               _json_bytes({"file": "geoip.dat", "sha256": digest, "updated_at": manifest["published_at"]}),
               target / "manifest.json")
    old_hashes = {n: file_hash(root / n) for n in NAMES}
    budget = sum(len(s) if isinstance(s, bytes) else s.stat().st_size for s in sources)
    budget += sum((root / n).stat().st_size for n in NAMES if old_hashes[n] is not None)
    rb.require_space(config, "before durable isolated switch", [(root, budget + max(s.stat().st_size for s in sources if not isinstance(s, bytes)) + rb.MIB)])
    stage = root / PREPARING
    stage.mkdir(mode=0o700)
    rb.fsync_dir(root)
    checkpoint("preparing-created")
    intent = {"schema_version": 1, "old": previous, "new": digest, "files": {}}
    for index, (name, source) in enumerate(zip(NAMES, sources)):
        new, old = stage / f"new-{index}", stage / f"old-{index}"
        if isinstance(source, bytes):
            _atomic_write(new, source)
        else:
            _atomic_copy(source, new)
        if old_hashes[name] is not None:
            _atomic_copy(root / name, old)
            if file_hash(old) != old_hashes[name]:
                raise ValueError("Source changed during preparation")
        intent["files"][name] = {"old": old_hashes[name], "new": file_hash(new)}
        if index == 0:
            checkpoint("preparing-partial")
    _atomic_write(stage / "intent.json", _json_bytes(intent))
    rb.fsync_dir(stage)
    checkpoint("preparing-ready")
    os.rename(stage, root / PENDING)
    rb.fsync_dir(root)
    checkpoint("intent")
    intent = load(root)
    apply(root, intent, "new", checkpoint)
    verify(config, root, intent, "new")
    cleanup(root, checkpoint)
    return {"from": previous, "to": digest, "changed": True}


def kill_at(config, digest, point):
    pid = os.fork()
    if pid == 0:
        try:
            def checkpoint(name):
                if name == point:
                    os.kill(os.getpid(), signal.SIGKILL)
            switch(config, digest, checkpoint)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(2)
    _, status = os.waitpid(pid, 0)
    if not os.WIFSIGNALED(status) or os.WTERMSIG(status) != signal.SIGKILL:
        raise RuntimeError("Child did not reach requested SIGKILL checkpoint")


def rehearsal(config, parent, digest):
    cases = []
    def crash_switch(local, target):
        previous = rb.output_snapshot(local, "geoip")["geoip.dat"]
        point = "version.json" if not cases else "latest.json"
        kill_at(local, target, point)
        start = time.monotonic()
        result = recover(local)
        seconds = round(time.monotonic() - start, 3)
        expected = previous if point == "version.json" else target
        action = "rollback" if point == "version.json" else "roll-forward"
        if result != {"action": action, "sha256": expected}:
            raise ValueError("Unexpected recovery decision")
        if recover(local) != {"action": "none", "sha256": expected}:
            raise ValueError("Recovery is not idempotent")
        cases.append({"checkpoint": point, "signal": "SIGKILL", "action": action, "sha256": expected, "recovery_seconds": seconds})
        if expected != target:
            switch(local, target)
        return {"from": previous, "to": target, "changed": True}
    result = rb.rehearse(config, parent, digest, switch=crash_switch)
    result["scope"] = "isolated-crash-recovery"
    result["crashes"] = cases
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, Path("/root"), args.target)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Crash rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
