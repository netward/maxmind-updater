"""Read-only, explicit safe replan for an accepted isolated disposition.

A plan is a proposal, not authority to write. No generation advance, durable
writer intent, promotion, or publication. Execution is a separate contract.
"""
from pathlib import Path

import integrated_disposition as d
import integrated_writer as writer
import rehearse_integrated_preparation as r
from split_publication_locks import StalePreparation

rb, life = r.rb, r.life
ACTIONS = {"old-old": ["geoip", "module"], "new-old": ["module"], "new-new": [],
           "old-same": ["geoip"], "new-same": []}


class FreshPreparationRequired(ValueError):
    """The explicitly selected input set no longer matches the sealed plan."""


def assert_idle(locks):
    locks.require("prepare")
    for name in (writer.INTENT, writer.STAGE, ".generation-stage",
                 ".safe-replan.json", ".safe-replan.preparing"):
        if rb.present(locks.directory / name):
            raise ValueError("Unresolved cycle or generation state: " + name)
    if any(locks.directory.glob("disposed-*.preparing")):
        raise ValueError("Unresolved disposition scratch")


def selected_archive(locks, intent_sha, archive_sha):
    path = d.archive_path(locks, intent_sha)
    if not isinstance(archive_sha, str) or not rb.DIGEST.fullmatch(archive_sha):
        raise ValueError("Expected complete disposition archive SHA256")
    raw = d.read_private(path)
    if d.digest(raw) != archive_sha:
        raise ValueError("Disposition archive SHA256 mismatch")
    envelope = d.decode(raw)
    if (set(envelope) != {"schema_version", "intent_sha256", "intent_hex", "state",
                          "endpoint", "reason"}
            or type(envelope["schema_version"]) is not int or envelope["schema_version"] != 1
            or envelope["intent_sha256"] != intent_sha
            or envelope["endpoint"] not in ACTIONS
            or envelope["reason"] != "stale-generation-and-endpoints"):
        raise ValueError("Invalid disposition archive")
    original = bytes.fromhex(envelope["intent_hex"])
    if d.digest(original) != intent_sha:
        raise ValueError("Original intent SHA256 mismatch")
    return path, raw, envelope, d.decode(original)


def verify_inputs(source, source_config, sources, builder, record):
    """Check selected inputs, not merely the old private snapshot."""
    if r.prepared.mark(source, source_config, builder) != record["geoip_fingerprint"]:
        raise FreshPreparationRequired("Selected GeoIP inputs changed")
    mod = record["module_seal"]
    if (r.check_sources(sources) != mod["sources"]
            or r.module_mark(source, source_config, sources) != mod["fingerprint"]):
        raise FreshPreparationRequired("Selected Module inputs changed")


def plan(locks, intent_sha, archive_sha, source, source_config, sources, *,
         builder=r.BUILDER, cache_origin=None):
    """Build a deterministic proposal for exactly the disposed endpoint.

    Caller holds the preparation lease and owns stable selected inputs
    (host rehearsal additionally holds the legacy global lock). A later
    generation requires explicit investigation, not silent reauthorization.
    """
    assert_idle(locks)
    root = life.isolated_root(locks.config, locks.store)
    source, sources, builder = map(Path, (source, sources, builder))
    if any(not p.is_absolute() or p.resolve() != p for p in (source, sources, builder)):
        raise ValueError("Expected canonical selected input paths")
    with r.dat_verification_scope():
        state = locks.capture()
        path, raw, envelope, record = selected_archive(locks, intent_sha, archive_sha)
        if envelope["state"] != state:
            raise StalePreparation("Disposition endpoint or generation changed")
        endpoint = d.verify_record(locks, state, record, source_config,
                                   cache_origin=cache_origin)
        if endpoint != envelope["endpoint"]:
            raise ValueError("Disposition endpoint classification mismatch")
        verify_inputs(source, source_config, sources, builder, record)
        # Recheck the epoch and entire publication state after expensive
        # validation; preparation lease excludes other cooperating planners.
        with locks.lock("publication"):
            assert_idle(locks)
            if locks.state() != state or d.read_private(path) != raw:
                raise StalePreparation("Publication or disposition changed during planning")
        operations = list(ACTIONS[endpoint])
        return {"schema_version": 1, "kind": "isolated-safe-replan-proposal",
                "workspace": str(root.parent), "intent_sha256": intent_sha,
                "archive_sha256": archive_sha, "token": state, "endpoint": endpoint,
                "target": {"geoip": record["geo_seal"]["digest"],
                           "module": record["module_seal"]["sha256"]},
                "inputs": {"source": str(source), "module_sources": str(sources),
                           "builder": str(builder),
                           "cache_origin": str(cache_origin) if cache_origin is not None else None,
                           "geoip_fingerprint": record["geoip_fingerprint"],
                           "module_fingerprint": record["module_seal"]["fingerprint"],
                           "module_source_hashes": record["module_seal"]["sources"]},
                "operations": operations, "expected_generation": state["generation"] + len(operations),
                "publication_authorized": False, "promotion_authorized": False}


def validate_plan(locks, proposal, intent_sha, archive_sha, source, source_config,
                  sources, *, builder=r.BUILDER, cache_origin=None):
    """Full revalidation, not permission to execute a caller-supplied plan."""
    locks.require("prepare")
    if not isinstance(proposal, dict):
        raise ValueError("Invalid safe replan proposal")
    # Cheap fence check before expensive revalidation. Capture still checks
    # lower journals and the complete state in plan().
    with locks.lock("publication"):
        if proposal.get("token", {}).get("generation") != locks.read_generation():
            raise StalePreparation("Safe replan proposal generation changed")
    current = plan(locks, intent_sha, archive_sha, source, source_config, sources,
                   builder=builder, cache_origin=cache_origin)
    if r._json_bytes(current) != r._json_bytes(proposal):
        raise StalePreparation("Safe replan proposal differs from verified state")
    return current
