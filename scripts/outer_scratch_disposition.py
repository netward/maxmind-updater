"""Archive exact abandoned admission or uncommitted execution receipt bytes.

Never adopt a staged receipt as writer authority. Archive before clearing
the active receipt (if any), then clear the execution scratch last.
"""
import os
from pathlib import Path

import outer_disposition as outer
from split_publication_locks import StalePreparation

e, r, d, rb = outer.execution, outer.r, outer.d, outer.rb


def archive_path(locks, expected):
    if not isinstance(expected, str) or not rb.DIGEST.fullmatch(expected):
        raise ValueError("Expected complete execution scratch SHA256")
    return locks.directory / ("disposed-outer-scratch-" + expected + ".json")


def assert_idle(locks, preparing):
    from integrated_writer import INTENT as CYCLE, STAGE as CYCLE_STAGE
    locks.require("prepare", "publication")
    for name in (CYCLE, CYCLE_STAGE, ".generation-stage"):
        if rb.present(locks.directory / name):
            raise ValueError("Unresolved cycle or generation state")
    if any(p != preparing for p in locks.directory.glob("disposed-*.preparing")):
        raise ValueError("Unresolved unrelated disposition scratch")


def records(active, scratch, archive, preparing):
    result = tuple(d.read_private(p) if rb.present(p) else None
                   for p in (active, scratch, archive, preparing))
    a, s, committed, staged = result
    if committed is not None and staged is not None:
        raise ValueError("Conflicting scratch disposition archive and preparation")
    if committed is None and s is None:
        raise ValueError("Expected execution scratch or committed archive")
    if s is None and a is not None:
        raise ValueError("Active receipt without execution scratch")
    return result


def decode_receipt(raw, proposal_sha):
    obj = d.decode(raw)
    if (set(obj) != {"schema_version", "proposal_sha256", "proposal", "completed", "state"}
            or type(obj["schema_version"]) is not int or obj["schema_version"] != 2):
        raise ValueError("Unsupported execution scratch receipt")
    e.check_selection(obj["proposal"], proposal_sha)
    if obj["proposal_sha256"] != proposal_sha:
        raise ValueError("Execution scratch proposal mismatch")
    return obj


def dispose(locks, scratch_sha, active_sha, state_sha, proposal_sha, intent_sha, archive_sha,
            source, config, sources, *, builder=r.BUILDER, cache_origin=None,
            checkpoint=lambda _: None):
    """Select both exact records (active_sha=None for unadmitted scratch)."""
    locks.require("prepare")
    archive = archive_path(locks, scratch_sha)
    preparing = archive.with_suffix(".preparing")
    active = locks.directory / e.INTENT
    scratch = locks.directory / e.STAGE
    if (not isinstance(state_sha, str) or not rb.DIGEST.fullmatch(state_sha)
            or (active_sha is not None and (not isinstance(active_sha, str)
                                           or not rb.DIGEST.fullmatch(active_sha)))):
        raise ValueError("Invalid selected state or active receipt SHA256")
    source, sources, builder = map(Path, (source, sources, builder))
    with r.dat_verification_scope():
        with locks.lock("publication"):
            assert_idle(locks, preparing)
            selected = records(active, scratch, archive, preparing)
            a, s, committed, staged = selected
            if committed is None:
                raw_active, raw_scratch = a, s
            else:
                saved = d.decode(committed)
                raw_active = bytes.fromhex(saved["active_hex"]) if saved["active_hex"] is not None else None
                raw_scratch = bytes.fromhex(saved["scratch_hex"])
                if (a is not None and a != raw_active) or (s is not None and s != raw_scratch):
                    raise ValueError("Execution records differ from committed archive")
            if (d.digest(raw_scratch) != scratch_sha
                    or (d.digest(raw_active) if raw_active is not None else None) != active_sha):
                raise ValueError("Selected execution record SHA256 mismatch")
            current = locks.state()
            if d.digest(r._json_bytes(current)) != state_sha:
                raise StalePreparation("Selected current state changed")
        candidate = decode_receipt(raw_scratch, proposal_sha)
        proposal = candidate["proposal"]
        record = e.selected_context(locks, proposal, intent_sha, archive_sha,
                                    source, sources, builder, cache_origin)
        if candidate["state"] != current:
            raise StalePreparation("Execution scratch does not match current state")
        if raw_active is None:
            if candidate["completed"] != [] or current != proposal["token"]:
                raise ValueError("Expected unadmitted initial scratch")
            kind = "abandoned-admission"
            endpoint = proposal["endpoint"]
        else:
            previous = decode_receipt(raw_active, proposal_sha)
            if previous["proposal"] != proposal:
                raise ValueError("Execution scratch proposal differs from active receipt")
            endpoint, operation, advanced = outer.classify(
                locks, proposal, previous, current, record, config, cache_origin, fence_gap=1)
            if (not advanced or operation is None
                    or candidate["completed"] != previous["completed"] + [operation]):
                raise ValueError("Expected exactly next uncommitted execution receipt")
            kind = "uncommitted-next-receipt"
        # Verify the observed endpoint, not authorize the candidate receipt.
        e.check_receipt(locks, proposal, candidate["completed"], current,
                        record, config, cache_origin)
        e.verify_provenance(locks, proposal, record, source, config, sources, builder, cache_origin)
        payload = r._json_bytes({"schema_version": 1, "kind": "isolated-execution-scratch-disposition",
                                 "classification": kind, "scratch_sha256": scratch_sha,
                                 "scratch_hex": raw_scratch.hex(), "active_sha256": active_sha,
                                 "active_hex": raw_active.hex() if raw_active is not None else None,
                                 "proposal_sha256": proposal_sha, "source_archive_sha256": archive_sha,
                                 "state_sha256": state_sha, "state": current, "endpoint": endpoint,
                                 "publication_authorized": False, "promotion_authorized": False})
        if len(payload) > d.MAX_RECORD:
            raise ValueError("Execution scratch disposition exceeds limit")
        if committed is not None and committed != payload:
            raise ValueError("Conflicting committed scratch disposition archive")
        if staged is not None and staged != payload:
            raise ValueError("Conflicting scratch disposition preparation")
        checkpoint("validated")
        with locks.lock("publication"):
            assert_idle(locks, preparing)
            if locks.state() != current:
                raise StalePreparation("Publication changed during scratch disposition")
            if records(active, scratch, archive, preparing) != selected:
                raise ValueError("Selected scratch disposition records changed")
            e.check_archive(locks, proposal)
            if committed is None:
                if staged is None:
                    r.module.write(preparing, payload, 0o600)
                    checkpoint("archive-preparing")
                if d.read_private(preparing) != payload or rb.present(archive):
                    raise ValueError("Scratch disposition preparation changed")
                os.rename(preparing, archive)
                rb.fsync_dir(locks.directory)
                checkpoint("archive-committed")
            if d.read_private(archive) != payload or rb.present(preparing):
                raise ValueError("Scratch disposition archive verification failed")
            # Leave execution scratch as the blocker until active receipt is
            # removed. A crash at either unlink is safely retryable.
            if a is not None:
                if d.read_private(active) != raw_active:
                    raise ValueError("Active execution receipt changed")
                active.unlink()
                rb.fsync_dir(locks.directory)
                checkpoint("active-removed")
            if s is not None:
                if d.read_private(scratch) != raw_scratch:
                    raise ValueError("Execution scratch changed")
                scratch.unlink()
                rb.fsync_dir(locks.directory)
                checkpoint("scratch-removed")
            if locks.state() != current or rb.present(active) or rb.present(scratch):
                raise ValueError("Scratch disposition postcondition failed")
        return {"scratch_sha256": scratch_sha, "active_sha256": active_sha,
                "archive": str(archive), "archive_sha256": d.digest(payload),
                "state_sha256": state_sha, "classification": kind, "endpoint": endpoint,
                "generation": current["generation"], "intent_clear": True,
                "publication_unchanged": True, "publication_authorized": False,
                "promotion_authorized": False, "production_integration": False}
