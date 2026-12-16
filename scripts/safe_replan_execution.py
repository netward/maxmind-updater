"""Isolated Safe Replan with explicit recovery at receipted boundaries.

A receipt is durable before the publication lock is released. Missing,
legacy or torn receipts and changed epochs fail closed; this is not nested
Emergency recovery or stale outer-intent disposition.
"""
import os
from pathlib import Path

import safe_replan as planner
import integrated_disposition as d
import rehearse_integrated_preparation as r
from split_publication_locks import StalePreparation

rb, life = r.rb, r.life
INTENT = ".safe-replan.json"
STAGE = ".safe-replan.preparing"


def check_intent(locks, payload):
    locks.require("prepare", "publication")
    if rb.present(locks.directory / STAGE) or d.read_private(locks.directory / INTENT) != payload:
        raise ValueError("Safe replan execution intent changed")


def check_archive(locks, proposal):
    path = d.archive_path(locks, proposal["intent_sha256"])
    if d.digest(d.read_private(path)) != proposal["archive_sha256"]:
        raise ValueError("Selected disposition archive changed")


def verify_provenance(locks, proposal, record, source, config, sources, builder, origin):
    root = life.isolated_root(locks.config, locks.store)
    snap = root.parent / "prepared-inputs"
    planner.verify_inputs(source, config, sources, builder, record)
    if (r.prepared.mark(snap, config, snap / "converter") != record["geoip_fingerprint"]
            or d.verify_snapshot_cache(snap, config, root.parent / "independent-cache",
                                       origin=origin) != proposal["target"]["geoip"]):
        raise ValueError("Prepared GeoIP provenance changed")
    return r.verify_module(locks, snap, config, sources, record["module_seal"])


def verify_geo(locks, state, record):
    geo = record["geo_seal"]
    root = life.isolated_root(locks.config, locks.store)
    expected_pin = {"schema_version": 1, "sha256": geo["digest"], "files": geo["files"]}
    if state["pin"] != expected_pin or state["geoip"]["geoip.dat"] != geo["digest"]:
        raise ValueError("Safe replan GeoIP endpoint mismatch")
    life.handoff.verify_pin(locks.config, root, locks.store, expected_pin)
    if life.retention.protected_baseline(root) != geo["digest"]:
        raise ValueError("Safe replan protected baseline mismatch")



def payload_for(proposal, proposal_sha, completed, state):
    raw = r._json_bytes({"schema_version": 2, "proposal_sha256": proposal_sha,
                         "proposal": proposal, "completed": list(completed), "state": state})
    if len(raw) > d.MAX_RECORD:
        raise ValueError("Execution intent exceeds limit")
    return raw


def persist(locks, payload, checkpoint, point):
    locks.require("prepare", "publication")
    path, stage = (locks.directory / name for name in (INTENT, STAGE))
    r.module.write(stage, payload, 0o600)
    checkpoint(point + "-preparing")
    os.replace(stage, path)
    rb.fsync_dir(locks.directory)
    checkpoint(point + "-committed")


def check_selection(proposal, proposal_sha):
    if (not isinstance(proposal_sha, str) or not rb.DIGEST.fullmatch(proposal_sha)
            or d.digest(r._json_bytes(proposal)) != proposal_sha):
        raise ValueError("Selected proposal SHA256 mismatch")


def assert_resume_idle(locks):
    from integrated_writer import INTENT as CYCLE, STAGE as CYCLE_STAGE
    for name in (STAGE, CYCLE, CYCLE_STAGE, ".generation-stage"):
        if rb.present(locks.directory / name):
            raise ValueError("Unresolved cycle or generation state: " + name)
    if any(locks.directory.glob("disposed-*.preparing")):
        raise ValueError("Unresolved disposition scratch")


def check_receipt(locks, proposal, completed, state, record, config, origin):
    """Verify exact operation prefix, full state and immutable endpoints."""
    operations = proposal["operations"]
    initial = proposal["token"]
    if (not isinstance(completed, list) or completed != operations[:len(completed)]
            or len(completed) > len(operations)
            or type(state["generation"]) is not int
            or state["generation"] != initial["generation"] + len(completed)):
        raise ValueError("Invalid execution receipt prefix")
    if "geoip" not in completed:
        if state["pin"] != initial["pin"] or state["geoip"] != initial["geoip"]:
            raise ValueError("Unreceipted GeoIP change")
    else:
        verify_geo(locks, state, record)
    if "module" not in completed:
        if state["module"] != initial["module"]:
            raise ValueError("Unreceipted Module change")
    elif state["module"]["module.txt"] != record["module_seal"]["sha256"]:
        raise ValueError("Receipt Module target mismatch")
    # Reuse disposition validation of immutable original/current endpoints,
    # consumed or unconsumed seals and source/cache integrity.
    endpoint = d.verify_record(locks, state, record, config, cache_origin=origin)
    expected = proposal["endpoint"]
    if "geoip" in completed:
        expected = "new-same" if expected == "old-same" else "new-old"
    if "module" in completed:
        expected = "new-new"
    if endpoint != expected:
        raise ValueError("Receipt endpoint classification mismatch")


def selected_context(locks, proposal, intent_sha, archive_sha, source, sources, builder, cache_origin):
    """Reconstruct admitted proposal from independent archive and input selection."""
    root = life.isolated_root(locks.config, locks.store)
    _, _, envelope, record = planner.selected_archive(locks, intent_sha, archive_sha)
    operations = planner.ACTIONS[envelope["endpoint"]]
    expected = {"schema_version": 1, "kind": "isolated-safe-replan-proposal",
                "workspace": str(root.parent), "intent_sha256": intent_sha,
                "archive_sha256": archive_sha, "token": envelope["state"],
                "endpoint": envelope["endpoint"],
                "target": {"geoip": record["geo_seal"]["digest"], "module": record["module_seal"]["sha256"]},
                "inputs": {"source": str(source), "module_sources": str(sources),
                           "builder": str(builder), "cache_origin": str(cache_origin) if cache_origin is not None else None,
                           "geoip_fingerprint": record["geoip_fingerprint"],
                           "module_fingerprint": record["module_seal"]["fingerprint"],
                           "module_source_hashes": record["module_seal"]["sources"]},
                "operations": operations,
                "expected_generation": envelope["state"]["generation"] + len(operations),
                "publication_authorized": False, "promotion_authorized": False}
    if (not operations or r._json_bytes(expected) != r._json_bytes(proposal)
            or any(not p.is_absolute() or p.resolve() != p for p in (source, sources, builder))):
        raise ValueError("Outer receipt selection differs from original proposal")
    return record


def resume(locks, proposal_sha, intent_sha, archive_sha, source, config, sources,
           *, builder=r.BUILDER, cache_origin=None, checkpoint=lambda _: None):
    """Explicitly select the original admitted proposal; never infer a receipt."""
    locks.require("prepare")
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        with locks.lock("publication"):
            assert_resume_idle(locks)
            raw = d.read_private(locks.directory / INTENT)
            outer = d.decode(raw)
            if (set(outer) != {"schema_version", "proposal_sha256", "proposal", "completed", "state"}
                    or type(outer["schema_version"]) is not int or outer["schema_version"] != 2):
                raise ValueError("Unsupported outer receipt; investigation required")
            proposal, completed, state = (outer[k] for k in ("proposal", "completed", "state"))
            check_selection(proposal, proposal_sha)
            if outer["proposal_sha256"] != proposal_sha:
                raise ValueError("Outer receipt proposal SHA256 mismatch")
            if locks.read_generation() != state["generation"] or locks.state() != state:
                raise StalePreparation("Outer receipt no longer matches publication")
            check_intent(locks, raw)
        record = selected_context(locks, proposal, intent_sha, archive_sha,
                                  source, sources, builder, cache_origin)
        check_receipt(locks, proposal, completed, state, record, config, cache_origin)
        verify_provenance(locks, proposal, record, source, config, sources, builder, cache_origin)
        with locks.lock("publication"):
            assert_resume_idle(locks)
            check_intent(locks, raw)
            check_archive(locks, proposal)
            if locks.state() != state:
                raise StalePreparation("Outer receipt changed during verification")
        return run(locks, proposal, proposal_sha, record, source, config, sources,
                   builder, cache_origin, checkpoint, completed, state, raw)


def execute(locks, proposal, proposal_sha, intent_sha, archive_sha, source, config, sources,
            *, builder=r.BUILDER, cache_origin=None, checkpoint=lambda _: None):
    """Admit a fresh proposal; existing outer intent is never overwritten."""
    locks.require("prepare")
    check_selection(proposal, proposal_sha)
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        proposal = planner.validate_plan(locks, proposal, intent_sha, archive_sha,
                                         source, config, sources, builder=builder,
                                         cache_origin=cache_origin)
        state = proposal["token"]
        _, _, _, record = planner.selected_archive(locks, intent_sha, archive_sha)
        payload = payload_for(proposal, proposal_sha, [], state)
        checkpoint("validated")
        with locks.lock("publication"):
            planner.assert_idle(locks)
            if locks.state() != state:
                raise StalePreparation("Safe replan changed before intent admission")
            check_archive(locks, proposal)
            if proposal["operations"]:
                persist(locks, payload, checkpoint, "intent")
        return run(locks, proposal, proposal_sha, record, source, config, sources,
                   builder, cache_origin, checkpoint, [], state, payload)


def run(locks, proposal, proposal_sha, record, source, config, sources, builder,
        cache_origin, checkpoint, completed, state, payload):
    """Each receipt is written under the existing fenced publication lock."""
    root = life.isolated_root(locks.config, locks.store)
    geo, mod = record["geo_seal"], record["module_seal"]
    operations = proposal["operations"]
    completed = list(completed)
    resumed_prefix = list(completed)
    for operation in operations[len(completed):]:
        content = verify_provenance(locks, proposal, record, source, config,
                                    sources, builder, cache_origin)
        checkpoint("before-" + operation)
        def commit():
            check_intent(locks, payload)
            check_archive(locks, proposal)
            if operation == "geoip":
                result = r.prepared.publish_sealed(
                    locks, state, geo, config, root.parent / "independent-cache",
                    checkpoint=lambda name: checkpoint("geo:" + name))
            elif operation == "module":
                result = r.module.publish(locks, content,
                    checkpoint=lambda name: checkpoint("module:" + name))
            else:
                raise ValueError("Unknown replan operation")
            current = locks.state()
            if current["generation"] != state["generation"] + 1 or result["changed"] is not True:
                raise StalePreparation("Safe replan fenced operation changed")
            verify_geo(locks, current, record)
            if operation == "geoip":
                if current["module"] != state["module"]:
                    raise ValueError("GeoIP commit changed module")
            elif (current["pin"] != state["pin"] or current["geoip"] != state["geoip"]
                    or current["module"]["module.txt"] != mod["sha256"]):
                raise ValueError("Module commit changed GeoIP or target differs")
            checkpoint("before-receipt-" + operation)
            receipt = payload_for(proposal, proposal_sha, completed + [operation], current)
            persist(locks, receipt, checkpoint, "receipt-" + operation)
            return {"state": current, "receipt": receipt}
        result = locks.commit(state, commit)
        checkpoint("after-" + operation)
        current = locks.capture()
        if (current != result["result"]["state"] or current["generation"] != result["generation"]):
            raise StalePreparation("Safe replan fenced operation changed")
        state = current
        payload = result["result"]["receipt"]
        completed.append(operation)
    verify_provenance(locks, proposal, record, source, config, sources, builder, cache_origin)
    verify_geo(locks, state, record)
    if (state["generation"] != proposal["expected_generation"]
            or state["module"]["module.txt"] != mod["sha256"]
            or r.module.coherent(locks, root)[0] != mod["sha256"]):
        raise ValueError("Safe replan final audit mismatch")
    checkpoint("before-finalize")
    with locks.lock("publication"):
        if locks.state() != state:
            raise StalePreparation("Safe replan changed before finalization")
        check_archive(locks, proposal)
        if operations:
            assert_resume_idle(locks)
            check_intent(locks, payload)
            (locks.directory / INTENT).unlink()
            rb.fsync_dir(locks.directory)
        else:
            planner.assert_idle(locks)
    return {"schema_version": 1, "proposal_sha256": proposal_sha,
            "archive_sha256": proposal["archive_sha256"], "initial_generation": proposal["token"]["generation"],
            "generation": state["generation"], "operations": completed,
            "resumed_prefix": resumed_prefix, "committed_this_call": completed[len(resumed_prefix):],
            "final_state": state, "intent_clear": True, "cache_verified": True,
            "journal_clear": True, "retention_clear": True,
            "archive_unchanged": True, "rebuild_invoked": False,
            "module_render_invoked": False, "promotion_authorized": False,
            "production_integration": False}
