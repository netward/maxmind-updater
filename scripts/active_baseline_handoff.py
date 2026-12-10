"""Durable active MaxMind handoff, only in an exclusively owned private copy.

latest.json remains the sole commit point. The outer intent binds both
immutable releases and pin states before the nested publication journal.
Caller holds the global updater lock. No real Candidate authorization.
"""
from copy import deepcopy
import os
from pathlib import Path

import rehearse_pin_rotation as rotation
import release_retention as retention
from geobase_release import _json_bytes, validate_build, dat_verification_scope

rb, mode, baseline, journal = rotation.rb, rotation.mode, rotation.baseline, rotation.journal
INTENT, PREP, PIN_STAGE = retention.HANDOFF, retention.HANDOFF_PREP, retention.HANDOFF_PIN


def root_for(config, store):
    root = baseline.store_root(config, store)
    retention.private_transaction_root(root)
    retention.assert_no_deletion(root)
    return root


def phases(root):
    return [name for name in (journal.PREPARING, journal.PENDING, journal.DONE)
            if rb.present(root / name)]


def verify_pin(config, root, store, pin):
    if (not isinstance(pin, dict) or set(pin) != {"schema_version", "sha256", "files"} or
            type(pin["schema_version"]) is not int or pin["schema_version"] != 1 or
            not isinstance(pin["sha256"], str) or not rb.DIGEST.fullmatch(pin["sha256"]) or
            not isinstance(pin["files"], dict) or set(pin["files"]) != rb.GEO_FILES or
            any(not isinstance(v, str) or not rb.DIGEST.fullmatch(v) for v in pin["files"].values()) or
            pin["files"]["geoip.dat"] != pin["sha256"]):
        raise ValueError("Invalid handoff pin")
    for parent in (root, store):
        path, _ = rb.release(parent, pin["sha256"], config)
        if mode.hashes(path) != pin["files"]:
            raise ValueError("Handoff immutable release differs from intent")


def write_stage(path, value):
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(_json_bytes(value))
        handle.flush()
        os.fsync(handle.fileno())
    rb.fsync_dir(path.parent)


def read_intent(config, root, store):
    journal.file_hash(root / INTENT)
    intent = retention.read_json(root / INTENT)
    if (set(intent) != {"schema_version", "old", "new", "module"} or
            type(intent["schema_version"]) is not int or intent["schema_version"] != 1):
        raise ValueError("Invalid handoff intent")
    for key in ("old", "new"):
        verify_pin(config, root, store, intent[key])
    if intent["old"]["sha256"] == intent["new"]["sha256"]:
        raise ValueError("Handoff digests must differ")
    if rb.output_snapshot(config, "module") != intent["module"]:
        raise ValueError("Handoff module changed")
    return intent


@dat_verification_scope()
def recover(config, store, checkpoint=lambda _: None):
    root = root_for(config, store)
    from publication_authority import require
    require(root)
    phase = phases(root)
    prep, path, stage = root / PREP, root / INTENT, store / PIN_STAGE
    if len(phase) > 1:
        raise ValueError("Conflicting handoff publication phases")
    if rb.present(prep):
        if rb.present(path) or rb.present(stage) or phase:
            raise ValueError("Conflicting handoff preparation")
        journal.file_hash(prep)
        pin = baseline.inspect(config, store)
        verify_pin(config, root, store, pin)
        if rb.output_snapshot(config, "geoip")["geoip.dat"] != pin["sha256"]:
            raise ValueError("Handoff preparation active/pin mismatch")
        prep.unlink()
        rb.fsync_dir(root)
        return {"action": "discard-preparing", "sha256": pin["sha256"]}
    if not rb.present(path):
        if rb.present(stage):
            raise ValueError("Handoff pin stage without intent")
        return None
    intent = read_intent(config, root, store)
    old, new = intent["old"], intent["new"]
    journal.file_hash(root / "latest.json")
    pointer = rb.validate_manifest(root / "latest.json", "releases", "geoip.dat", "geoip")["sha256"]
    if pointer not in (old["sha256"], new["sha256"]):
        raise ValueError("Unrecognized handoff pointer")
    selected = new if pointer == new["sha256"] else old
    actual_pin = baseline.inspect(config, store)
    if actual_pin not in (old, new) or (selected == old and actual_pin != old):
        raise ValueError("Unrecognized handoff pin state")
    if rb.present(stage):
        journal.file_hash(stage)
        if selected != new:
            raise ValueError("Unexpected pin stage before commit")
    if phase:
        nested = root / phase[0] / "intent.json"
        if rb.present(nested):
            journal.file_hash(nested)
            record = retention.read_json(nested)
            if record.get("old") != old["sha256"] or record.get("new") != new["sha256"]:
                raise ValueError("Nested publication does not match handoff")
        elif phase[0] == journal.PENDING:
            raise ValueError("Missing nested publication intent")
        elif phase[0] == journal.PREPARING and selected != old:
            raise ValueError("Invalid handoff preparing pointer")
    result = journal.recover(config, checkpoint=lambda name: checkpoint("journal-" + name),
                             _handoff=True)
    if result["sha256"] != selected["sha256"]:
        raise ValueError("Handoff commit point changed during recovery")
    if rb.present(stage):
        stage.unlink()
        rb.fsync_dir(store)
    if actual_pin != selected:
        write_stage(stage, selected)
        checkpoint("pin-staged")
        os.replace(stage, store / baseline.PIN)
        rb.fsync_dir(store)
        checkpoint("pin-committed")
    if (baseline.inspect(config, store) != selected or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != selected["sha256"] or
            rb.output_snapshot(config, "module") != intent["module"]):
        raise ValueError("Handoff postcondition failed")
    checkpoint("before-cleanup")
    path.unlink()
    rb.fsync_dir(root)
    return {"action": "roll-forward" if selected == new else "rollback",
            "sha256": selected["sha256"]}


@dat_verification_scope()
def handoff(config, store, source_config, workspace, digest, *, checkpoint=lambda _: None):
    """Stage verified new MaxMind, switch publication, then reconcile pin.

    The caller must establish MaxMind provenance and verify current input
    fingerprint before calling (refresh does so). Recovery never reads the
    builder/cache: the already verified hot/cold copies are authoritative.
    """
    root = root_for(config, store)
    from publication_authority import require
    require(root)
    retention.assert_no_handoff(root)
    if phases(root):
        raise ValueError("Unresolved publication journal")
    source = rb.root_for(source_config).resolve()
    if root == source or root.is_relative_to(source) or source.is_relative_to(root):
        raise ValueError("Handoff requires separate publication")
    if workspace != root.parent / "independent-cache" or workspace.resolve() != workspace:
        raise ValueError("Expected sibling independent workspace")
    journal.private_dir(workspace)
    old = baseline.inspect(config, store)
    verify_pin(config, root, store, old)
    public = rb.output_snapshot(config, "geoip")
    if public["geoip.dat"] != old["sha256"]:
        raise ValueError("Handoff requires active pinned MaxMind")
    module = rb.output_snapshot(config, "module")
    local = deepcopy(source_config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    if rb.output_snapshot(local, "geoip")["geoip.dat"] != digest:
        raise ValueError("Independent digest mismatch")
    src, manifest = rb.release(workspace / "geobase", digest, local)
    _, previous = rb.release(store, old["sha256"], config)
    validate_build(src / "geoip.dat", config, src / "report.json", previous)
    hot = root / "releases" / digest
    if rb.present(hot):
        rotation.clear_scratch(hot)
        canonical, existing = rb.release(root, digest, config)
        if (any(existing[k] != manifest[k] for k in ("sha256", "size_bytes", "groups", "tags")) or
                journal.file_hash(canonical / "report.json") != journal.file_hash(src / "report.json")):
            raise ValueError("Existing hot handoff release differs")
    else:
        rotation.copy_verified(config, src, hot, checkpoint=checkpoint, label="hot")
    cold = store / "releases" / digest
    rotation.copy_verified(config, hot, cold, checkpoint=checkpoint, label="cold")
    new = {"schema_version": 1, "sha256": digest, "files": mode.hashes(hot)}
    verify_pin(config, root, store, new)
    if (baseline.inspect(config, store) != old or rb.output_snapshot(config, "geoip") != public or
            rb.output_snapshot(config, "module") != module):
        raise ValueError("Handoff source changed during staging")
    if new == old:
        return {"old": digest, "new": digest, "changed": False, "promotion_authorized": False}
    if digest == old["sha256"]:
        raise ValueError("Handoff same digest with different metadata")
    write_stage(root / PREP, {"schema_version": 1, "old": old, "new": new, "module": module})
    checkpoint("handoff-preparing")
    os.rename(root / PREP, root / INTENT)
    rb.fsync_dir(root)
    checkpoint("handoff-intent")
    journal.switch(config, digest, checkpoint=lambda name: checkpoint("journal-" + name),
                   _handoff=True)
    checkpoint("publication-committed")
    result = recover(config, store, checkpoint)
    if result != {"action": "roll-forward", "sha256": digest}:
        raise ValueError("Handoff did not commit")
    return {"old": old["sha256"], "new": digest, "changed": True,
            "old_preserved": True, "hot_cold_equal": True,
            "promotion_authorized": False}
