"""Consolidated isolated publication lifecycle. Never a production entrypoint.

Caller holds the global updater lock and controls all private writers.
Only historical MaxMind surrogates, never provider promotion.
"""
from copy import deepcopy
from pathlib import Path
import time

import rehearse_pin_rotation as rotation
import active_baseline_handoff as handoff
import release_retention as retention
from geobase_release import dat_verification_scope
from build_cache import (BUILDER, enabled, fingerprint, geoip_inputs,
                         run_independent_geoip)

rb, mode, baseline, journal = rotation.rb, rotation.mode, rotation.baseline, rotation.journal
CACHE = "work/build-cache-maxmind-baseline.json"


def isolated_root(config, store):
    root = baseline.store_root(config, store)
    retention.private_transaction_root(root)
    return root


@dat_verification_scope()
def startup(config, store):
    root = isolated_root(config, store)
    phases = [name for name in (journal.PREPARING, journal.PENDING, journal.DONE)
              if rb.present(root / name)]
    deletion = retention.deletion_pending(root)
    pending_handoff = retention.handoff_pending(root)
    if len(phases) > 1 or (deletion and (phases or pending_handoff)):
        raise ValueError("Conflicting lifecycle transactions")
    start = time.monotonic()
    # A pending publication may contain mixed endpoints: recover it first.
    # A pending deletion has coherent endpoints and must not start pruning
    # unrelated releases when the controller is trying to fall back.
    handoff_result = handoff.recover(config, store) if pending_handoff else None
    removed = retention.recover_pending(config) if deletion else 0
    result = journal.recover(config)
    pin = baseline.inspect(config, store)
    if retention.protected_baseline(root) != pin["sha256"]:
        raise ValueError("Startup pin verification failed")
    retention.assert_no_deletion(root)
    return {"journal": result, "handoff": handoff_result, "deletion_pending": deletion,
            "deletion_recovered": removed, "pin": pin["sha256"],
            "seconds": round(time.monotonic() - start, 3)}


def independent_config(source_config, workspace):
    local = deepcopy(source_config)
    local["paths"]["output_geoip_path"] = str(workspace / "geobase/geoip.dat")
    return local


def verify_cache(source, source_config, workspace, *, builder=BUILDER):
    local = independent_config(source_config, workspace)
    inputs = geoip_inputs(source, local)
    inputs["builder"] = Path(builder)
    state_path = workspace / CACHE
    journal.file_hash(state_path)
    state = retention.read_json(state_path)
    snapshot = rb.output_snapshot(local, "geoip")
    if (set(state) != {"schema_version", "fingerprint", "outputs"} or
            type(state["schema_version"]) is not int or state["schema_version"] != 1 or
            state["fingerprint"] != fingerprint(local, "geoip", inputs) or
            state["outputs"] != snapshot):
        raise ValueError("Independent cache is not verified for current inputs")
    return snapshot["geoip.dat"]


@dat_verification_scope()
def refresh(config, store, fixture, source, source_config, *, eligible=False,
            builder=BUILDER):
    """Refresh a verified independent baseline using durable active handoff.

    Ineligible active surrogate must first be switched by fallback().
    No surrogate activation is used as a workaround for active handoff.
    """
    root = isolated_root(config, store)
    source_root = rb.root_for(source_config).resolve()
    if (root == source_root or root.is_relative_to(source_root) or
            source_root.is_relative_to(root)):
        raise ValueError("Lifecycle requires separate publication")
    if type(eligible) is not bool or not enabled(source_config):
        raise ValueError("Refresh requires explicit eligibility and enabled cache")
    recovered = startup(config, store)
    requested = "auto" if eligible else "maxmind"
    initial = mode.plan(config, store, fixture, requested, eligible=eligible)
    pin = baseline.inspect(config, store)
    if initial["from"] == fixture["sha256"] and not eligible:
        raise ValueError("Fallback required before refreshing ineligible surrogate")
    public = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    workspace = root.parent / "independent-cache"
    workspace.mkdir(mode=0o700, exist_ok=True)
    start = time.monotonic()
    built = run_independent_geoip(source, source_config, workspace, builder=builder)
    build_seconds = round(time.monotonic() - start, 3)
    digest = verify_cache(source, source_config, workspace, builder=builder)
    if digest != built["sha256"]:
        raise ValueError("Builder result differs from verified cache")
    if baseline.inspect(config, store) != pin or any(
            rb.output_snapshot(config, k) != v for k, v in public.items()):
        raise ValueError("Refresh changed publication or pin")
    rotated = None
    if digest != pin["sha256"]:
        start = time.monotonic()
        if initial["from"] == fixture["sha256"]:
            rotated = rotation.rotate(config, store, fixture, source_config, workspace, digest)
        else:
            if digest == fixture["sha256"]:
                raise ValueError("New baseline collides with surrogate")
            rotated = handoff.handoff(config, store, source_config, workspace, digest)
        rotated["seconds"] = round(time.monotonic() - start, 3)
    else:
        src, manifest = rb.release(workspace / "geobase", digest,
                                   independent_config(source_config, workspace))
        pinned, previous = rb.release(store, digest, config)
        if (any(manifest[k] != previous[k] for k in ("sha256", "size_bytes", "groups", "tags")) or
                journal.file_hash(src / "report.json") != journal.file_hash(pinned / "report.json")):
            raise ValueError("Independent same-pin release differs")
    decision = mode.apply(config, store, fixture, requested, eligible=eligible)
    if (baseline.inspect(config, store)["sha256"] != digest or
            retention.protected_baseline(root) != digest or
            rb.output_snapshot(config, "module") != public["module"]):
        raise ValueError("Refresh postcondition failed")
    return {"startup": recovered, "build": {**built, "seconds": build_seconds},
            "rotation": rotated, "decision": decision, "cache_verified": True,
            "module_unchanged": True, "promotion_authorized": False}


@dat_verification_scope()
def fallback(config, store, fixture):
    """Explicit emergency path: recover outstanding intent, no build or prune."""
    start = time.monotonic()
    recovered = startup(config, store)
    before = rb.output_snapshot(config, "module")
    decision = mode.apply(config, store, fixture, "auto", eligible=False)
    if (decision["to"] != recovered["pin"] or decision["selected_mode"] != "maxmind" or
            rb.output_snapshot(config, "module") != before):
        raise ValueError("Fallback postcondition failed")
    return {"startup": recovered, "decision": decision,
            "elapsed_seconds": round(time.monotonic() - start, 3),
            "build_invoked": False, "new_prune_invoked": False,
            "module_unchanged": True, "promotion_authorized": False}


@dat_verification_scope()
def audit(config, store, source, source_config, *, builder=BUILDER, cache_origin=None):
    root = isolated_root(config, store)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Pending publication transaction")
    retention.assert_no_handoff(root)
    retention.assert_no_deletion(root)
    pin = baseline.inspect(config, store)
    if retention.protected_baseline(root) != pin["sha256"]:
        raise ValueError("Audit pin verification failed")
    if cache_origin is None:
        digest = verify_cache(source, source_config, root.parent / "independent-cache",
                              builder=builder)
    else:
        # Only the existing isolated clone identity contract; never rewrite
        # cache metadata or grant authority to a relocated cache.
        from integrated_disposition import verify_snapshot_cache
        if Path(builder) != Path(source) / "converter":
            raise ValueError("Expected copied converter for clone audit")
        digest = verify_snapshot_cache(Path(source), source_config,
                                      root.parent / "independent-cache", origin=cache_origin)
    if digest != pin["sha256"]:
        raise ValueError("Audit cache does not match pin")
    return {"pin": digest, "active": rb.output_snapshot(config, "geoip")["geoip.dat"],
            "module": rb.output_snapshot(config, "module")["module.txt"],
            "cache_verified": True, "journal_clear": True, "retention_clear": True,
            "promotion_authorized": False}
