"""Explicit archival of a stale schema-2 outer intent after a nested fence gap.

No publication, no generation advance, no fresh authority. The caller must
independently select receipt, proposal, original disposition and current
state hashes. Exact same-state archival retries are supported; conflicting
records, unrelated scratch, pending lower journals and unsupported gaps fail closed.
"""
import os
from pathlib import Path

import safe_replan_execution as execution
from split_publication_locks import StalePreparation

r, d, rb, life = execution.r, execution.d, execution.rb, execution.life


def archive_path(locks, expected):
    if not isinstance(expected, str) or not rb.DIGEST.fullmatch(expected):
        raise ValueError("Expected complete outer receipt SHA256")
    return locks.directory / ("disposed-outer-" + expected + ".json")


def classify(locks, proposal, outer, current, record, config, origin, *, fence_gap=2):
    """Classify an explicitly selected one- or two-fence gap, never authority."""
    if type(fence_gap) is not int or fence_gap not in (1, 2):
        raise ValueError("Unsupported outer fence gap")
    initial, operations = proposal["token"], proposal["operations"]
    completed, receipt = outer["completed"], outer["state"]
    if (not isinstance(completed, list) or completed != operations[:len(completed)]
            or len(completed) > len(operations)
            or (fence_gap == 2 and len(completed) == len(operations))
            or set(receipt) != {"generation", "pin", "geoip", "module"}
            or type(receipt["generation"]) is not int
            or receipt["generation"] != initial["generation"] + len(completed)):
        raise ValueError("Unsupported outer receipt prefix")
    if current["generation"] != receipt["generation"] + fence_gap:
        raise StalePreparation("Expected exact two-fence nested gap" if fence_gap == 2
                               else "Expected exact one-fence boundary gap")
    # At a clean boundary a later fence may invalidate even a complete
    # receipt. Verify the entire earlier token, not just endpoint digests.
    if fence_gap == 1 and current == {**receipt, "generation": current["generation"]}:
        execution.check_receipt(locks, proposal, completed, receipt, record, config, origin)
        endpoint = proposal["endpoint"]
        if "geoip" in completed:
            endpoint = "new-same" if endpoint == "old-same" else "new-old"
        if "module" in completed:
            endpoint = "new-new"
        operation = operations[len(completed)] if len(completed) < len(operations) else None
        return endpoint, operation, False
    if len(completed) == len(operations):
        raise ValueError("Completed receipt endpoint changed")
    # Earlier completed operations must still match full snapshots. No
    # historical staged-seal check against a consumed GeoIP stage.
    if "geoip" not in completed:
        if receipt["pin"] != initial["pin"] or receipt["geoip"] != initial["geoip"]:
            raise ValueError("Invalid historical GeoIP receipt")
    elif receipt["pin"] != current["pin"] or receipt["geoip"] != current["geoip"]:
        raise ValueError("Previously receipted GeoIP changed")
    if receipt["module"] != initial["module"]:
        raise ValueError("Invalid historical Module receipt")
    operation = operations[len(completed)]
    endpoint = d.verify_record(locks, current, record, config, cache_origin=origin)
    if operation == "geoip":
        if current["module"] != receipt["module"]:
            raise ValueError("Unreceipted GeoIP operation changed Module")
        if current["pin"] == receipt["pin"] and current["geoip"] == receipt["geoip"]:
            advanced = False
        else:
            execution.verify_geo(locks, current, record)
            advanced = True
    elif operation == "module":
        if current["pin"] != receipt["pin"] or current["geoip"] != receipt["geoip"]:
            raise ValueError("Unreceipted Module operation changed GeoIP")
        if current["module"] == receipt["module"]:
            advanced = False
        elif current["module"]["module.txt"] == proposal["target"]["module"]:
            advanced = True
        else:
            raise ValueError("Unsupported Module endpoint")
    else:
        raise ValueError("Unknown next operation")
    expected = proposal["endpoint"]
    if "geoip" in completed or (operation == "geoip" and advanced):
        expected = "new-same" if expected == "old-same" else "new-old"
    if operation == "module" and advanced:
        expected = "new-new"
    if endpoint != expected:
        raise ValueError("Unexpected post-fence endpoint")
    return endpoint, operation, advanced


def assert_archival_idle(locks, stage):
    """Allow only this selected archive's scratch, never execution scratch."""
    from integrated_writer import INTENT as CYCLE, STAGE as CYCLE_STAGE
    locks.require("prepare", "publication")
    for name in (execution.STAGE, CYCLE, CYCLE_STAGE, ".generation-stage"):
        if rb.present(locks.directory / name):
            raise ValueError("Unresolved cycle or generation state: " + name)
    if any(p != stage for p in locks.directory.glob("disposed-*.preparing")):
        raise ValueError("Unresolved unrelated disposition scratch")


def selected_records(path, archive, stage):
    """Read exact private files; only an active intent or durable archive is authority."""
    active = d.read_private(path) if rb.present(path) else None
    archived = d.read_private(archive) if rb.present(archive) else None
    scratch = d.read_private(stage) if rb.present(stage) else None
    if active is None and (archived is None or scratch is not None):
        raise ValueError("Expected active receipt or committed archive without scratch")
    if archived is not None and scratch is not None:
        raise ValueError("Conflicting committed archive and scratch")
    return active, archived, scratch


def dispose(locks, receipt_sha, state_sha, proposal_sha, intent_sha, archive_sha,
            source, config, sources, *, builder=r.BUILDER, cache_origin=None,
            checkpoint=lambda _: None, fence_gap=2):
    """Archive or retry exactly one selected stale receipt at the same state.

    A complete matching archival scratch may be committed only while the
    original active receipt still exists. A committed archive is never
    replaced. An archive-only retry is a fully verified read-only audit.
    """
    locks.require("prepare")
    if type(fence_gap) is not int or fence_gap not in (1, 2):
        raise ValueError("Unsupported outer fence gap")
    path = locks.directory / execution.INTENT
    archive = archive_path(locks, receipt_sha)
    stage = archive.with_suffix(".preparing")
    if not isinstance(state_sha, str) or not rb.DIGEST.fullmatch(state_sha):
        raise ValueError("Expected complete current state SHA256")
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        with locks.lock("publication"):
            assert_archival_idle(locks, stage)
            selected = selected_records(path, archive, stage)
            active, archived, scratch = selected
            raw = active if active is not None else bytes.fromhex(d.decode(archived)["receipt_hex"])
            if d.digest(raw) != receipt_sha:
                raise ValueError("Selected outer receipt SHA256 mismatch")
            outer = d.decode(raw)
            if (set(outer) != {"schema_version", "proposal_sha256", "proposal", "completed", "state"}
                    or type(outer["schema_version"]) is not int or outer["schema_version"] != 2):
                raise ValueError("Unsupported outer receipt")
            proposal = outer["proposal"]
            execution.check_selection(proposal, proposal_sha)
            if outer["proposal_sha256"] != proposal_sha:
                raise ValueError("Outer receipt proposal mismatch")
            current = locks.state()
            if d.digest(r._json_bytes(current)) != state_sha:
                raise StalePreparation("Selected current state changed")
        record = execution.selected_context(locks, proposal, intent_sha, archive_sha,
                                            source, sources, builder, cache_origin)
        endpoint, operation, advanced = classify(locks, proposal, outer, current, record,
                                                   config, cache_origin, fence_gap=fence_gap)
        execution.verify_provenance(locks, proposal, record, source, config,
                                    sources, builder, cache_origin)
        payload = r._json_bytes({"schema_version": 1, "kind": "isolated-stale-outer-disposition",
                                 "receipt_sha256": receipt_sha, "receipt_hex": raw.hex(),
                                 "proposal_sha256": proposal_sha, "source_archive_sha256": archive_sha,
                                 "state_sha256": state_sha, "state": current,
                                 "endpoint": endpoint, "next_operation": operation,
                                 "endpoint_advanced": advanced,
                                 "reason": ("exact-two-fence-gap-and-coherent-endpoint" if fence_gap == 2
                                            else "exact-one-fence-gap-and-coherent-endpoint"),
                                 "publication_authorized": False, "promotion_authorized": False})
        if len(payload) > d.MAX_RECORD:
            raise ValueError("Outer disposition exceeds limit")
        if archived is not None and archived != payload:
            raise ValueError("Conflicting outer disposition archive")
        if scratch is not None and scratch != payload:
            raise ValueError("Conflicting outer disposition scratch")
        checkpoint("validated")
        with locks.lock("publication"):
            assert_archival_idle(locks, stage)
            if locks.state() != current:
                raise StalePreparation("Publication changed during outer disposition")
            if selected_records(path, archive, stage) != selected:
                raise ValueError("Selected outer disposition records changed")
            execution.check_archive(locks, proposal)
            if archived is None:
                if active is None:
                    raise ValueError("Active receipt missing before archival")
                if scratch is None:
                    r.module.write(stage, payload, 0o600)
                    checkpoint("archive-preparing")
                # The exact staged bytes were rechecked under publication
                # lock. Never discard unknown or partially written bytes.
                if d.read_private(stage) != payload or rb.present(archive):
                    raise ValueError("Outer disposition scratch verification failed")
                os.rename(stage, archive)
                rb.fsync_dir(locks.directory)
                checkpoint("archive-committed")
            if d.read_private(archive) != payload or rb.present(stage):
                raise ValueError("Outer disposition archive verification failed")
            if active is not None:
                execution.check_intent(locks, raw)
                path.unlink()
                rb.fsync_dir(locks.directory)
                checkpoint("intent-removed")
            if locks.state() != current or rb.present(path):
                raise ValueError("Outer disposition postcondition failed")
        return {"receipt_sha256": receipt_sha, "state_sha256": state_sha,
                "archive": str(archive), "archive_sha256": d.digest(payload),
                "endpoint": endpoint, "next_operation": operation,
                "endpoint_advanced": advanced, "generation": current["generation"],
                "intent_clear": True, "publication_unchanged": True,
                "source_archive_unchanged": True, "publication_authorized": False,
                "promotion_authorized": False, "production_integration": False}
