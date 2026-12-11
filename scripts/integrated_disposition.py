"""Explicit archival of a provably stale isolated integrated cycle.

Never invoked by emergency or normal publication. No new writer authority,
generation change, replan, or deletion of prepared payloads.
"""
import hashlib
import json
import os
from pathlib import Path

# Initialize the existing rehearsal bootstrap (including server/ on sys.path)
# before importing server modules, also when invoked as a standalone CLI.
import rehearse_integrated_preparation as r
import integrated_writer as writer
from build_cache import fingerprint, geoip_inputs
from publication_authority import marker

rb, life = r.rb, r.life
MAX_RECORD = 256 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_private(path):
    if life.journal.file_hash(path) is None or path.lstat().st_mode & 0o077:
        raise ValueError("Missing or unsafe disposition file")
    if path.stat().st_size > MAX_RECORD:
        raise ValueError("Oversized disposition file")
    return path.read_bytes()


def decode(raw):
    record = json.loads(raw)
    if not isinstance(record, dict) or r._json_bytes(record) != raw:
        raise ValueError("Noncanonical disposition JSON")
    return record


def archive_path(locks, expected):
    if not isinstance(expected, str) or not rb.DIGEST.fullmatch(expected):
        raise ValueError("Expected complete intent SHA256")
    return locks.directory / ("disposed-" + expected + ".json")


def verify_snapshot_cache(snap, source_config, workspace, *, origin=None):
    """Check copied payloads at their actual location and fingerprint at origin.

    Independent cache fingerprints intentionally bind the output path. A
    rehearsal clone does not become an independently authorized build cache.
    Only the original cache path is substituted when recomputing its identity.
    """
    if origin is None or origin == workspace:
        return life.verify_cache(snap, source_config, workspace, builder=snap / "converter")
    if (not isinstance(origin, Path) or not origin.is_absolute()
            or origin.name != "independent-cache" or origin.resolve() != origin
            or origin.parent.parent != workspace.parent.parent
            or not origin.parent.name.startswith("mmu-concurrent-build-")
            or not workspace.parent.name.startswith("mmu-stale-disposition-")):
        raise ValueError("Invalid original cache path for isolated clone")
    original_config = life.independent_config(source_config, origin)
    local = life.independent_config(source_config, workspace)
    inputs = geoip_inputs(snap, original_config)
    inputs["builder"] = snap / "converter"
    metadata = workspace / life.CACHE
    life.journal.file_hash(metadata)
    cached = life.retention.read_json(metadata)
    actual = rb.output_snapshot(local, "geoip")
    if (set(cached) != {"schema_version", "fingerprint", "outputs"}
            or type(cached["schema_version"]) is not int or cached["schema_version"] != 1
            or cached["fingerprint"] != fingerprint(original_config, "geoip", inputs)
            or cached["outputs"] != actual):
        raise ValueError("Cloned cache differs from original fingerprint or outputs")
    return actual["geoip.dat"]


def verify_record(locks, state, record, source_config, *, cache_origin=None):
    root = life.isolated_root(locks.config, locks.store)
    if marker(root) is None:
        raise ValueError("Disposition requires enrolled isolated root")
    if (set(record) != {"schema_version", "token", "geo_seal", "module_seal", "geoip_fingerprint"}
            or type(record["schema_version"]) is not int or record["schema_version"] != 1):
        raise ValueError("Invalid integrated cycle record")
    token, geo, mod = (record[k] for k in ("token", "geo_seal", "module_seal"))
    if (set(token) != {"generation", "pin", "geoip", "module"}
            or type(token["generation"]) is not int or token["generation"] < 1
            or set(geo) != {"schema_version", "digest", "previous_pin", "files"}
            or type(geo["schema_version"]) is not int or geo["schema_version"] != 1
            or set(mod) != {"schema_version", "sha256", "size_bytes", "fingerprint", "sources"}
            or type(mod["schema_version"]) is not int or mod["schema_version"] != 1
            or type(mod["size_bytes"]) is not int
            or geo["previous_pin"] != token["pin"]
            or not rb.DIGEST.fullmatch(geo["digest"])
            or not rb.DIGEST.fullmatch(mod["sha256"])
            or not rb.DIGEST.fullmatch(record["geoip_fingerprint"])):
        raise ValueError("Invalid disposition seal/token")
    old_pin = token["pin"]
    old_geo, old_mod = old_pin["sha256"], token["module"]["module.txt"]
    new_geo, new_mod = geo["digest"], mod["sha256"]
    same_module = old_mod == new_mod
    if (old_geo == new_geo or token["geoip"]["geoip.dat"] != old_geo
            or geo["files"]["geoip.dat"] != new_geo):
        raise ValueError("Invalid distinct cycle endpoints")
    life.handoff.verify_pin(locks.config, root, locks.store, old_pin)
    # Bind the original snapshots to immutable old endpoint bytes, not just
    # their payload digests. The flat version is derived from the manifest.
    _, manifest = rb.release(root, old_geo, locks.config)
    expected_geo = {"geoip.dat": old_geo, "latest.json": old_pin["files"]["manifest.json"],
                    **{f"releases/{old_geo}/{n}": h for n, h in old_pin["files"].items()}}
    if locks.config.get("build", {}).get("write_sha256", True):
        expected_geo["geoip.dat.sha256"] = old_pin["files"]["geoip.dat.sha256"]
    if locks.config.get("build", {}).get("write_version_json", True):
        expected_geo["version.json"] = digest(r._json_bytes(
            {"file": "geoip.dat", "sha256": old_geo, "updated_at": manifest["published_at"]}))
    _, hashes = r.module.release(root, old_mod)
    expected_mod = dict(hashes)
    expected_mod.update({f"module-releases/{old_mod}/{file}": hashes[name]
                         for name, file in zip(r.module.NAMES, r.module.FILES)})
    if token["geoip"] != expected_geo or token["module"] != expected_mod:
        raise ValueError("Original endpoint snapshot mismatch")
    new_pin = {"schema_version": 1, "sha256": new_geo, "files": geo["files"]}
    current_geo, current_mod = state["geoip"]["geoip.dat"], state["module"]["module.txt"]
    delta = state["generation"] - token["generation"]
    # Only the three known coherent post-emergency endpoint pairs. Refuse
    # resumable epochs and ambiguous one-fence old/old states.
    if current_geo == old_geo and current_mod == old_mod and delta >= (1 if same_module else 2):
        if state["pin"] != old_pin or state["geoip"] != token["geoip"] or state["module"] != token["module"]:
            raise ValueError("Old endpoint changed")
        r.prepared.check_seal(locks, token, geo)
        endpoint = "old-same" if same_module else "old-old"
    elif current_geo == new_geo and current_mod in (old_mod, new_mod) and delta >= (2 if current_mod == old_mod else 3):
        if state["pin"] != new_pin or (current_mod == old_mod and state["module"] != token["module"]):
            raise ValueError("New endpoint changed")
        life.handoff.verify_pin(locks.config, root, locks.store, new_pin)
        stage = root.parent / "prepared-release"
        life.journal.private_dir(stage)
        if (life.journal.file_hash(stage / "seal.json") is None
                or life.retention.read_json(stage / "seal.json") != geo
                or any(rb.present(stage / n) for n in ("hot", "cold"))):
            raise ValueError("Committed GeoIP seal mismatch")
        endpoint = "new-same" if same_module else ("new-old" if current_mod == old_mod else "new-new")
    else:
        raise ValueError("Cycle not provably stale at a supported endpoint")
    if same_module and state["module"] != token["module"]:
        raise ValueError("Same-digest module metadata changed")
    if r.module.coherent(locks, root)[0] != current_mod:
        raise ValueError("Module endpoint not coherent")
    snap = root.parent / "prepared-inputs"
    converter = snap / "converter"
    if (r.prepared.mark(snap, source_config, converter) != record["geoip_fingerprint"]
            or verify_snapshot_cache(snap, source_config, root.parent / "independent-cache",
                                     origin=cache_origin) != new_geo):
        raise ValueError("Prepared GeoIP provenance changed")
    r.verify_module(locks, snap, source_config, snap / "module-sources", mod)
    return endpoint


def disposition(locks, expected, source_config, *, cache_origin=None, checkpoint=lambda _: None):
    """Caller holds preparation lock. Archive exact bytes before unlink.

    Retry is bounded to the same captured publication state. A subsequent
    emergency or unrelated writer requires explicit investigation.
    """
    locks.require("prepare")
    path = locks.directory / writer.INTENT
    archive = archive_path(locks, expected)
    scratch = archive.with_suffix(".preparing")
    if rb.present(locks.directory / writer.STAGE):
        raise ValueError("Unresolved cycle preparation")
    with r.dat_verification_scope():
        state = locks.capture()
        active = rb.present(path)
        archived = rb.present(archive)
        if active:
            raw = read_private(path)
            if digest(raw) != expected or writer.load(locks) != decode(raw):
                raise ValueError("Intent hash or content changed")
        elif archived:
            envelope = decode(read_private(archive))
            raw = bytes.fromhex(envelope["intent_hex"])
        else:
            raise ValueError("Expected intent or archive missing")
        if digest(raw) != expected:
            raise ValueError("Archived intent hash mismatch")
        record = decode(raw)
        endpoint = verify_record(locks, state, record, source_config, cache_origin=cache_origin)
        envelope = {"schema_version": 1, "intent_sha256": expected,
                    "intent_hex": raw.hex(), "state": state, "endpoint": endpoint,
                    "reason": "stale-generation-and-endpoints"}
        payload = r._json_bytes(envelope)
        if len(payload) > MAX_RECORD:
            raise ValueError("Disposition archive exceeds limit")
        with locks.lock("publication"):
            if locks.state() != state or rb.present(locks.directory / writer.STAGE):
                raise ValueError("Publication changed during disposition")
            if rb.present(path) != active or (active and read_private(path) != raw):
                raise ValueError("Cycle changed during disposition")
            if archived:
                if read_private(archive) != payload or rb.present(scratch):
                    raise ValueError("Conflicting disposition archive")
            else:
                if rb.present(archive) or not active:
                    raise ValueError("Disposition archive changed")
                if rb.present(scratch):
                    # Only disposable scratch for this exact stale intent,
                    # never a committed archive or an active cycle record.
                    read_private(scratch)
                    scratch.unlink()
                    rb.fsync_dir(locks.directory)
                r.module.write(scratch, payload, 0o600)
                checkpoint("archive-preparing")
                os.rename(scratch, archive)
                rb.fsync_dir(locks.directory)
                checkpoint("archive-committed")
            if read_private(archive) != payload:
                raise ValueError("Disposition archive verification failed")
            if active:
                path.unlink()
                rb.fsync_dir(locks.directory)
                checkpoint("intent-removed")
            if rb.present(path) or rb.present(scratch) or locks.state() != state:
                raise ValueError("Disposition postcondition failed")
        return {"intent_sha256": expected, "archive_sha256": digest(payload),
                "archive": str(archive), "endpoint": endpoint,
                "generation": state["generation"], "intent_clear": True,
                "already_disposed": not active, "publication_unchanged": True,
                "promotion_authorized": False}
