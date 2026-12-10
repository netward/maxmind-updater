#!/usr/bin/env python3
"""Fresh snapshot, sealed release copies, stale rejection and fenced import."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_concurrent_build as concurrent
import rehearse_rotation_crash as evidence_tools
import prepared_release as prepared
from split_publication_locks import SplitLocks, StalePreparation
from geobase_release import dat_verification_scope
from build_cache import BUILDER

life = concurrent.life
rb, mode, baseline = life.rb, life.mode, life.baseline


def exercise(config, store, fixture, source, source_config, expected, *, builder=BUILDER):
    root = life.isolated_root(config, store)
    locks = SplitLocks(config, store)
    locks.initialize()
    pin = baseline.inspect(config, store)
    module = rb.output_snapshot(config, "module")
    workspace = root.parent / "independent-cache"
    if (expected in (pin["sha256"], fixture["sha256"]) or rb.present(workspace) or
            any(rb.present(p / "releases" / expected) for p in (root, store))):
        raise ValueError("Expected distinct fresh target and empty cache")
    # Scope is one preparation/commit operation. Hits still reread and hash
    # actual bytes; no persistent trust, no skipped policy validation.
    with locks.lock("prepare"), dat_verification_scope() as profile:
        token = locks.capture()
        before = evidence_tools.snapshot_files(root)
        cold = evidence_tools.snapshot_files(store)
        start = time.monotonic()
        snap, converter, mark = prepared.snapshot_inputs(locks, source, source_config, builder)
        snapshot_seconds = round(time.monotonic() - start, 3)
        workspace.mkdir(mode=0o700)
        start = time.monotonic()
        print("Prepared release: build from private input snapshot", flush=True)
        built = life.run_independent_geoip(snap, source_config, workspace, builder=converter)
        build_seconds = round(time.monotonic() - start, 3)
        if (built != {"rebuilt": True, "sha256": expected} or
                life.verify_cache(snap, source_config, workspace, builder=converter) != expected):
            raise ValueError("Snapshot build differs from current MaxMind")
        start = time.monotonic()
        seal = prepared.seal_release(locks, token, source_config, workspace, expected)
        stage_seconds = round(time.monotonic() - start, 3)
        if evidence_tools.snapshot_files(root) != before or evidence_tools.snapshot_files(store) != cold:
            raise ValueError("Preparation modified public stores")
        # No publication lock held by preparation; emergency invalidates token.
        # Independent coordinator represents a cooperating emergency caller.
        fallback = SplitLocks(config, store).emergency(fixture)
        if fallback["generation"] != 1 or fallback["fallback"]["decision"]["to"] != pin["sha256"]:
            raise ValueError("Unexpected fallback")
        public_before = evidence_tools.snapshot_files(root)
        cold_before = evidence_tools.snapshot_files(store)
        stage_before = evidence_tools.snapshot_files(root.parent / "prepared-release")
        try:
            locks.commit(token, lambda: prepared.publish_sealed(
                locks, token, seal, source_config, workspace))
        except StalePreparation:
            pass
        else:
            raise ValueError("Stale prepared release was published")
        if (evidence_tools.snapshot_files(root) != public_before or
                evidence_tools.snapshot_files(store) != cold_before or
                evidence_tools.snapshot_files(root.parent / "prepared-release") != stage_before):
            raise ValueError("Stale import mutated files")
        fresh = locks.capture()
        if fresh["pin"] != pin or fresh["generation"] != 1:
            raise ValueError("Prepared baseline needs a new regression check")
        # Expensive source fingerprint and cache verification OUTSIDE publication lock.
        if (prepared.mark(source, source_config, builder) != mark or
                prepared.mark(snap, source_config, converter) != mark or
                life.verify_cache(snap, source_config, workspace, builder=converter) != expected):
            raise ValueError("Prepared input provenance changed")
        prepared.check_seal(locks, fresh, seal)
        start = time.monotonic()
        commit = locks.commit(fresh, lambda: prepared.publish_sealed(
            locks, fresh, seal, source_config, workspace))
        commit_seconds = round(time.monotonic() - start, 3)
    audit = life.audit(config, store, snap, source_config, builder=converter)
    if (commit["generation"] != 2 or not commit["result"]["changed"] or
            audit["active"] != expected or audit["pin"] != expected or
            rb.output_snapshot(config, "module") != module or
            prepared.mark(source, source_config, builder) != mark or
            prepared.mark(snap, source_config, converter) != mark or
            any(mode.hashes(p / "releases" / expected) != seal["files"] for p in (root, store)) or
            any(mode.hashes(p / "releases" / pin["sha256"]) != pin["files"] for p in (root, store))):
        raise ValueError("Prepared release audit failed")
    life.retention.assert_no_handoff(root)
    return {"old": pin["sha256"], "new": expected, "surrogate": fixture["sha256"],
            "input_fingerprint": mark, "snapshot_seconds": snapshot_seconds,
            "build_seconds": build_seconds, "stage_seconds": stage_seconds,
            "commit_seconds": commit_seconds, "build": built, "fallback": fallback,
            "commit": commit, "audit": audit, "verification": profile,
            "snapshot_verified": True, "staged_before_publication_lock": True,
            "stale_commit_rejected": True, "stale_files_unchanged": True,
            "source_inputs_unchanged": True, "old_preserved": True,
            "module_unchanged": True, "handoff_clear": True, "promotion_authorized": False}


def rehearsal(config, source, evidence, parent, *, builder=BUILDER):
    result = concurrent.rehearsal(config, source, evidence, parent,
                                  builder=builder, exercise_fn=exercise)
    result["scope"] = "isolated-prepared-release"
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    source = Path("/opt/maxmind-updater")
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((source / "config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, source, args.evidence, Path("/root"))
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Prepared release rejected: {exc}\n")


if __name__ == "__main__":
    main()
