"""Bounded isolated Safe Replan execution; interruption is fail-closed.

A new explicit proposal selection is required. Durable outer intent is not
a resumable authorization. Emergency remains independent; recovery of this
new outer intent is a separate contract.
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


def execute(locks, proposal, proposal_sha, intent_sha, archive_sha, source, config, sources,
            *, builder=r.BUILDER, cache_origin=None, checkpoint=lambda _: None):
    """Execute only an explicitly selected, freshly revalidated proposal.

    Caller owns stable input files and holds preparation lease. Each
    publication uses its own existing fenced lower transaction. Once an
    outer intent exists any failed/interrupted execution is preserved for
    investigation; this function never retries or repairs it.
    """
    locks.require("prepare")
    if not isinstance(proposal_sha, str) or not rb.DIGEST.fullmatch(proposal_sha):
        raise ValueError("Expected complete proposal SHA256")
    if d.digest(r._json_bytes(proposal)) != proposal_sha:
        raise ValueError("Selected proposal SHA256 mismatch")
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        proposal = planner.validate_plan(locks, proposal, intent_sha, archive_sha,
                                         source, config, sources, builder=builder,
                                         cache_origin=cache_origin)
        state = proposal["token"]
        root = life.isolated_root(locks.config, locks.store)
        _, _, _, record = planner.selected_archive(locks, intent_sha, archive_sha)
        geo, mod = record["geo_seal"], record["module_seal"]
        operations = proposal["operations"]
        payload = r._json_bytes({"schema_version": 1, "proposal_sha256": proposal_sha,
                                 "proposal": proposal})
        if len(payload) > d.MAX_RECORD:
            raise ValueError("Execution intent exceeds limit")
        path, stage = (locks.directory / name for name in (INTENT, STAGE))
        checkpoint("validated")
        with locks.lock("publication"):
            planner.assert_idle(locks)
            if locks.state() != state:
                raise StalePreparation("Safe replan changed before intent admission")
            check_archive(locks, proposal)
            if operations:
                r.module.write(stage, payload, 0o600)
                checkpoint("intent-preparing")
                os.rename(stage, path)
                rb.fsync_dir(locks.directory)
                checkpoint("intent-committed")
        completed = []
        for operation in operations:
            # Expensive input validation outside publication lock. The
            # preparation lease protects cooperative staging writers.
            content = verify_provenance(locks, proposal, record, source, config,
                                        sources, builder, cache_origin)
            checkpoint("before-" + operation)
            def commit():
                check_intent(locks, payload)
                check_archive(locks, proposal)
                if operation == "geoip":
                    return r.prepared.publish_sealed(
                        locks, state, geo, config, root.parent / "independent-cache",
                        checkpoint=lambda name: checkpoint("geo:" + name))
                if operation == "module":
                    return r.module.publish(locks, content,
                        checkpoint=lambda name: checkpoint("module:" + name))
                raise ValueError("Unknown replan operation")
            result = locks.commit(state, commit)
            checkpoint("after-" + operation)
            current = locks.capture()
            if current["generation"] != result["generation"] or result["result"]["changed"] is not True:
                raise StalePreparation("Safe replan fenced operation changed")
            verify_geo(locks, current, record)
            if operation == "geoip":
                if current["module"] != state["module"]:
                    raise ValueError("GeoIP commit changed module")
            else:
                if (current["pin"] != state["pin"] or current["geoip"] != state["geoip"]
                        or current["module"]["module.txt"] != mod["sha256"]):
                    raise ValueError("Module commit changed GeoIP or target differs")
            state = current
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
                check_intent(locks, payload)
                path.unlink()
                rb.fsync_dir(locks.directory)
            else:
                planner.assert_idle(locks)
        return {"schema_version": 1, "proposal_sha256": proposal_sha,
                "archive_sha256": archive_sha, "initial_generation": proposal["token"]["generation"],
                "generation": state["generation"], "operations": completed,
                "final_state": state, "intent_clear": True, "cache_verified": True,
                "journal_clear": True, "retention_clear": True,
                "archive_unchanged": True, "rebuild_invoked": False,
                "module_render_invoked": False, "promotion_authorized": False,
                "production_integration": False}
