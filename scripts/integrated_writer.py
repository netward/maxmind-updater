"""Durable isolated two-commit cycle; not a production writer.

The independent GeoIP/module transactions remain authoritative. The cycle
intent is private and is never read by emergency. Only the exact recorded
epoch and endpoints permit continuation. Ambiguous epochs fail closed.
"""
import os

import rehearse_integrated_preparation as r
from split_publication_locks import StalePreparation

INTENT = ".integrated-cycle.json"
STAGE = ".integrated-cycle.preparing"


def reject_replan(locks):
    for name in (".safe-replan.json", ".safe-replan.preparing"):
        if r.rb.present(locks.directory / name):
            raise ValueError("Unresolved safe replan execution")


def begin(locks, token, geo_seal, module_seal, mark):
    locks.require("prepare")
    reject_replan(locks)
    path, stage = (locks.directory / name for name in (INTENT, STAGE))
    if r.rb.present(path) or r.rb.present(stage):
        raise ValueError("Integrated cycle already exists")
    if geo_seal["previous_pin"] != token["pin"]:
        raise ValueError("Integrated cycle base mismatch")
    record = {"schema_version": 1, "token": token, "geo_seal": geo_seal,
              "module_seal": module_seal, "geoip_fingerprint": mark}
    with locks.lock("publication"):
        if locks.state() != token:
            raise StalePreparation("Integrated cycle base changed")
        r.module.write(stage, r._json_bytes(record), 0o600)
        os.rename(stage, path)
        r.rb.fsync_dir(locks.directory)
    return record


def load(locks):
    locks.require("prepare")
    reject_replan(locks)
    path, stage = (locks.directory / name for name in (INTENT, STAGE))
    if r.rb.present(stage):
        raise ValueError("Unresolved integrated cycle scratch")
    if r.life.journal.file_hash(path) is None or path.lstat().st_mode & 0o077:
        raise ValueError("Missing or unsafe integrated cycle intent")
    record = r.life.retention.read_json(path)
    if (not isinstance(record, dict) or set(record) !=
            {"schema_version", "token", "geo_seal", "module_seal", "geoip_fingerprint"} or
            type(record["schema_version"]) is not int or record["schema_version"] != 1):
        raise ValueError("Invalid integrated cycle intent")
    token, geo, mod = (record[k] for k in ("token", "geo_seal", "module_seal"))
    if (type(token["generation"]) is not int or token["generation"] < 1 or
            geo["previous_pin"] != token["pin"] or
            token["geoip"]["geoip.dat"] != token["pin"]["sha256"] or
            geo["files"]["geoip.dat"] != geo["digest"] or
            geo["digest"] == token["pin"]["sha256"] or
            not all(isinstance(v, str) and r.rb.DIGEST.fullmatch(v) for v in
                    (geo["digest"], mod["sha256"], record["geoip_fingerprint"]))):
        raise ValueError("Invalid integrated cycle endpoints")
    return record


def phase(locks, state, record):
    token, geo, mod = (record[k] for k in ("token", "geo_seal", "module_seal"))
    if state == token:
        return "before-geo"
    root = r.life.isolated_root(locks.config, locks.store)
    new_pin = {"schema_version": 1, "sha256": geo["digest"], "files": geo["files"]}
    if (state["pin"] != new_pin or state["geoip"]["geoip.dat"] != geo["digest"] or
            any(r.life.mode.hashes(p / "releases" / geo["digest"]) != geo["files"]
                for p in (root, locks.store))):
        raise StalePreparation("Integrated cycle GeoIP endpoint changed")
    if state["generation"] == token["generation"] + 1 and state["module"] == token["module"]:
        return "after-geo"
    # A same-digest module never consumes another epoch. An emergency
    # increment must not be mistaken for completion of a no-op commit.
    if mod["sha256"] == token["module"]["module.txt"]:
        raise StalePreparation("Same-digest cycle generation or module changed")
    if (state["generation"] == token["generation"] + 2 and
            state["module"]["module.txt"] == mod["sha256"] and
            r.module.coherent(locks, root)[0] == mod["sha256"]):
        return "after-module"
    raise StalePreparation("Integrated cycle generation or module changed")


def resume(locks, source, source_config, sources, builder, *, cache_origin=None, checkpoint=lambda _: None):
    locks.require("prepare")
    record = load(locks)
    root = r.life.isolated_root(locks.config, locks.store)
    snap = root.parent / "prepared-inputs"
    workspace = root.parent / "independent-cache"
    converter = snap / "converter"
    geo, mod = record["geo_seal"], record["module_seal"]
    state = locks.capture()
    initial = phase(locks, state, record)
    mark = record["geoip_fingerprint"]
    same_module = mod["sha256"] == record["token"]["module"]["module.txt"]
    from integrated_disposition import verify_snapshot_cache
    if (r.prepared.mark(source, source_config, builder) != mark or
            r.prepared.mark(snap, source_config, converter) != mark or
            verify_snapshot_cache(snap, source_config, workspace, origin=cache_origin) != geo["digest"]):
        raise ValueError("Integrated cycle GeoIP provenance changed")
    r.verify_module(locks, snap, source_config, sources, mod)
    # No generation or rebuilding on recovery; only sealed import if the
    # exact original state remains, or module commit if GeoIP committed.
    if initial == "before-geo":
        r.prepared.check_seal(locks, state, geo)
        checkpoint("before-geo")
        committed = locks.commit(state, lambda: r.prepared.publish_sealed(
            locks, state, geo, source_config, workspace,
            checkpoint=lambda name: checkpoint("geo:" + name)))
        checkpoint("after-geo")
        state = locks.capture()
        if state["generation"] != committed["generation"] or phase(locks, state, record) != "after-geo":
            raise StalePreparation("Integrated cycle changed after GeoIP")
    if not same_module and initial != "after-module":
        r.verify_module(locks, snap, source_config, sources, mod)
        locks.commit(state, lambda: r.module.publish(locks, r.sealed_bytes(locks, mod),
            checkpoint=lambda name: checkpoint("module:" + name)))
        checkpoint("after-module")
    if same_module:
        # Prove full unchanged module snapshot, not digest alone. No call
        # to commit() or publish() is made on this branch.
        r.verify_module(locks, snap, source_config, sources, mod)
        checkpoint("module-noop-verified")
    final = locks.capture()
    if phase(locks, final, record) != ("after-geo" if same_module else "after-module"):
        raise ValueError("Integrated cycle final endpoint mismatch")
    audit = r.life.audit(locks.config, locks.store, snap, source_config, builder=converter,
                         cache_origin=cache_origin)
    if (audit["active"] != geo["digest"] or audit["pin"] != geo["digest"] or
            audit["module"] != mod["sha256"]):
        raise ValueError("Integrated cycle audit mismatch")
    with locks.lock("publication"):
        if locks.state() != final or load(locks) != record:
            raise StalePreparation("Integrated cycle changed before cleanup")
        (locks.directory / INTENT).unlink()
        r.rb.fsync_dir(locks.directory)
    return {"resumed_from": initial, "generation": final["generation"],
            "audit": audit, "intent_clear": True, "rebuild_invoked": False,
            "module_render_invoked": False, "module_noop": same_module}
