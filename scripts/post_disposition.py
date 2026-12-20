"""Fresh, non-executable proposals after a committed isolated outer disposition."""
from pathlib import Path

import outer_disposition as outer
import outer_scratch_disposition as scratch
from split_publication_locks import StalePreparation

e, r, d, life = outer.execution, outer.r, outer.d, outer.life


def _receipt(encoded, digest, proposal_sha):
    if not isinstance(encoded, str):
        raise ValueError("Missing selected receipt")
    raw = bytes.fromhex(encoded)
    if d.digest(raw) != digest or raw.hex() != encoded:
        raise ValueError("Archived execution record SHA256 mismatch")
    return scratch.decode_receipt(raw, proposal_sha)


def _classify_scratch(saved, selected, candidate, locks, state, record, config, origin):
    proposal = candidate["proposal"]
    active_sha = selected["active_sha256"]
    if r._json_bytes(candidate["state"]) != r._json_bytes(state):
        raise StalePreparation("Archived scratch endpoint changed")
    if active_sha is None:
        if (saved["active_hex"] is not None or candidate["completed"] != []
                or r._json_bytes(proposal["token"]) != r._json_bytes(state)):
            raise ValueError("Invalid abandoned admission")
        endpoint = proposal["endpoint"]
        classification = "abandoned-admission"
    else:
        previous = _receipt(saved["active_hex"], active_sha, candidate["proposal_sha256"])
        endpoint, operation, advanced = outer.classify(
            locks, proposal, previous, state, record, config, origin, fence_gap=1)
        if not advanced or operation is None or candidate["completed"] != previous["completed"] + [operation]:
            raise ValueError("Invalid uncommitted next receipt")
        classification = "uncommitted-next-receipt"
    e.check_receipt(locks, proposal, candidate["completed"], state, record, config, origin)
    if selected["classification"] != classification:
        raise ValueError("Scratch classification mismatch")
    return endpoint, {"kind": "isolated-execution-scratch-disposition",
                      "classification": classification, "scratch_sha256": selected["scratch_sha256"],
                      "scratch_hex": saved["scratch_hex"], "active_sha256": active_sha,
                      "active_hex": saved["active_hex"]}


def _classify_outer(saved, selected, receipt, locks, state, record, config, origin):
    gap = state["generation"] - receipt["state"]["generation"]
    endpoint, operation, advanced = outer.classify(
        locks, receipt["proposal"], receipt, state, record, config, origin, fence_gap=gap)
    if selected["next_operation"] != operation or selected["endpoint_advanced"] is not advanced:
        raise ValueError("Receipt classification mismatch")
    return endpoint, {"kind": "isolated-stale-outer-disposition",
                      "receipt_sha256": selected["receipt_sha256"], "receipt_hex": saved["receipt_hex"],
                      "next_operation": operation, "endpoint_advanced": advanced,
                      "reason": ("exact-two-fence-gap-and-coherent-endpoint" if gap == 2
                                 else "exact-one-fence-gap-and-coherent-endpoint")}


def plan(locks, disposition, proposal_sha, intent_sha, archive_sha, source, config, sources,
         *, builder=r.BUILDER, cache_origin=None):
    """Select the prior disposition by its independently accepted result and hashes.

    The caller holds the preparation lease and owns stable inputs. No invocation
    of the mutation-capable archival, recovery or writer APIs is needed here.
    """
    e.planner.assert_idle(locks)
    root = life.isolated_root(locks.config, locks.store)
    source, sources, builder = map(Path, (source, sources, builder))
    if (not isinstance(disposition, dict)
            or ("scratch_sha256" in disposition) == ("receipt_sha256" in disposition)
            or disposition.get("intent_clear") is not True
            or disposition.get("publication_unchanged") is not True
            or not all(disposition.get(k) is False for k in (
                "publication_authorized", "promotion_authorized", "production_integration"))):
        raise ValueError("Expected accepted outer disposition")
    staged = "scratch_sha256" in disposition
    path = (scratch.archive_path(locks, disposition["scratch_sha256"]) if staged
            else outer.archive_path(locks, disposition["receipt_sha256"]))
    with r.dat_verification_scope():
        state = locks.capture()
        state_sha = d.digest(r._json_bytes(state))
        if (disposition["state_sha256"] != state_sha
                or type(disposition["generation"]) is not int
                or disposition["generation"] != state["generation"]):
            raise StalePreparation("Selected disposition state or generation changed")
        raw = d.read_private(path)
        if str(path) != disposition["archive"] or d.digest(raw) != disposition["archive_sha256"]:
            raise ValueError("Outer disposition archive path or SHA256 mismatch")
        saved = d.decode(raw)
        encoded, digest = (("scratch_hex", "scratch_sha256") if staged else ("receipt_hex", "receipt_sha256"))
        receipt = _receipt(saved[encoded], disposition[digest], proposal_sha)
        old = receipt["proposal"]
        record = e.selected_context(locks, old, intent_sha, archive_sha,
                                    source, sources, builder, cache_origin)
        classify = _classify_scratch if staged else _classify_outer
        endpoint, details = classify(saved, disposition, receipt, locks, state,
                                     record, config, cache_origin)
        expected = {"schema_version": 1, **details, "proposal_sha256": proposal_sha,
                    "source_archive_sha256": archive_sha, "state_sha256": state_sha,
                    "state": state, "endpoint": endpoint, "publication_authorized": False,
                    "promotion_authorized": False}
        if disposition["endpoint"] != endpoint or raw != r._json_bytes(expected):
            raise ValueError("Disposition differs from verified endpoint or records")
        e.verify_provenance(locks, old, record, source, config, sources, builder, cache_origin)
        if life.retention.protected_baseline(root) != state["pin"]["sha256"]:
            raise ValueError("Current baseline protection mismatch")
        with locks.lock("publication"):
            e.planner.assert_idle(locks)
            if locks.state() != state or d.read_private(path) != raw:
                raise StalePreparation("State or archive changed during post-disposition planning")
            e.check_archive(locks, old)
        # Recompute from the observed endpoint, never trim the old operation
        # prefix. An unreceipted operation can have advanced or rolled back.
        operations = list(e.planner.ACTIONS[endpoint])
        return {"schema_version": 1, "kind": "isolated-post-disposition-proposal",
                "workspace": str(root.parent), "intent_sha256": intent_sha,
                "archive_sha256": archive_sha, "prior_proposal_sha256": proposal_sha,
                "disposition_kind": details["kind"], "disposition_sha256": d.digest(raw),
                "state_sha256": state_sha, "token": state, "endpoint": endpoint,
                "target": old["target"], "inputs": old["inputs"], "operations": operations,
                "expected_generation": state["generation"] + len(operations),
                "publication_authorized": False, "promotion_authorized": False}


def validate_plan(locks, proposal, *selection, **options):
    """Rebuild the proposal and compare all canonical bytes under the same lease."""
    current = plan(locks, *selection, **options)
    if r._json_bytes(current) != r._json_bytes(proposal):
        raise StalePreparation("Post-disposition proposal differs from verified state")
    return current
