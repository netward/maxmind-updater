"""Explicit archival of a stale schema-2 outer intent after a nested fence gap.

No publication, no generation advance, no fresh authority. The caller must
independently select receipt, proposal, original disposition and current
state hashes. Pending lower journals, scratch and unsupported gaps fail closed.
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


def classify(locks, proposal, outer, current, record, config, origin):
    """Only one unreceipted operation plus a second fence, no inference of authority."""
    initial, operations = proposal["token"], proposal["operations"]
    completed, receipt = outer["completed"], outer["state"]
    if (not isinstance(completed, list) or completed != operations[:len(completed)]
            or len(completed) >= len(operations)
            or set(receipt) != {"generation", "pin", "geoip", "module"}
            or type(receipt["generation"]) is not int
            or receipt["generation"] != initial["generation"] + len(completed)):
        raise ValueError("Unsupported outer receipt prefix")
    if current["generation"] != receipt["generation"] + 2:
        raise StalePreparation("Expected exact two-fence nested gap")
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


def dispose(locks, receipt_sha, state_sha, proposal_sha, intent_sha, archive_sha,
            source, config, sources, *, builder=r.BUILDER, cache_origin=None,
            checkpoint=lambda _: None):
    """Archive exact stale bytes before unlink; never create a new proposal.

    Caller holds prepare and selects all digests. Both active receipt and
    a coherent current state are required. No scratch adoption or cleanup.
    """
    locks.require("prepare")
    path = locks.directory / execution.INTENT
    archive = archive_path(locks, receipt_sha)
    stage = archive.with_suffix(".preparing")
    if not isinstance(state_sha, str) or not rb.DIGEST.fullmatch(state_sha):
        raise ValueError("Expected complete current state SHA256")
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        with locks.lock("publication"):
            execution.assert_resume_idle(locks)
            raw = d.read_private(path)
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
                                                   config, cache_origin)
        execution.verify_provenance(locks, proposal, record, source, config,
                                    sources, builder, cache_origin)
        payload = r._json_bytes({"schema_version": 1, "kind": "isolated-stale-outer-disposition",
                                 "receipt_sha256": receipt_sha, "receipt_hex": raw.hex(),
                                 "proposal_sha256": proposal_sha, "source_archive_sha256": archive_sha,
                                 "state_sha256": state_sha, "state": current,
                                 "endpoint": endpoint, "next_operation": operation,
                                 "endpoint_advanced": advanced,
                                 "reason": "exact-two-fence-gap-and-coherent-endpoint",
                                 "publication_authorized": False, "promotion_authorized": False})
        if len(payload) > d.MAX_RECORD:
            raise ValueError("Outer disposition exceeds limit")
        checkpoint("validated")
        with locks.lock("publication"):
            execution.assert_resume_idle(locks)
            if locks.state() != current:
                raise StalePreparation("Publication changed during outer disposition")
            execution.check_intent(locks, raw)
            execution.check_archive(locks, proposal)
            if rb.present(archive):
                if d.read_private(archive) != payload:
                    raise ValueError("Conflicting outer disposition archive")
            else:
                r.module.write(stage, payload, 0o600)
                checkpoint("archive-preparing")
                os.rename(stage, archive)
                rb.fsync_dir(locks.directory)
                checkpoint("archive-committed")
            if d.read_private(archive) != payload or rb.present(stage):
                raise ValueError("Outer disposition archive verification failed")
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
