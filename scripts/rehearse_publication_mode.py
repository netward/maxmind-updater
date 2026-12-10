#!/usr/bin/env python3
"""Exercise publication mode decisions using two MaxMind releases, in a fresh private copy.

No real Candidate, production mode change, or redistribution authorization.
"""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import os
import fcntl
import json
from pathlib import Path
import sys
import time

import rehearse_baseline_store as baseline
import rehearse_public_rollback as rb
import rehearse_public_crash as journal
import release_retention as retention

MODES = ("maxmind", "candidate", "auto")


def hashes(path):
    if not rb.directory(path) or {p.name for p in path.iterdir()} != rb.GEO_FILES:
        raise ValueError("Invalid fixture release contents")
    return {name: journal.file_hash(path / name) for name in rb.GEO_FILES}


def plan(config, store, fixture, mode="maxmind", *, eligible=False):
    """Read-only plan for an explicitly identified historical MaxMind surrogate.

    Eligibility is an injected test input, not a production evidence decision.
    Integrity/transaction failures propagate; auto is not a broad exception handler.
    Caller holds the lock for plan plus apply.
    """
    if mode not in MODES or type(eligible) is not bool:
        raise ValueError("Invalid mode or fixture eligibility")
    if (not isinstance(fixture, dict) or set(fixture) != {"sha256", "files"} or
            not isinstance(fixture["sha256"], str) or not rb.DIGEST.fullmatch(fixture["sha256"]) or
            not isinstance(fixture["files"], dict) or set(fixture["files"]) != rb.GEO_FILES or
            any(not isinstance(v, str) or not rb.DIGEST.fullmatch(v) for v in fixture["files"].values()) or
            fixture["files"]["geoip.dat"] != fixture["sha256"]):
        raise ValueError("Invalid candidate surrogate")
    root = baseline.store_root(config, store)
    retention.assert_no_handoff(root)
    retention.assert_no_deletion(root)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Pending publication transaction")
    pin = baseline.inspect(config, store)
    base_digest, other = pin["sha256"], fixture["sha256"]
    if base_digest == other:
        raise ValueError("Baseline and surrogate must be distinct")
    hot = root / "releases" / base_digest
    if not rb.directory(root / "releases") or not rb.present(hot) or hashes(hot) != pin["files"]:
        raise ValueError("Hot baseline missing or mismatched; cold recovery is separate")
    current = rb.output_snapshot(config, "geoip")["geoip.dat"]
    if current not in (base_digest, other):
        raise ValueError("Unrecognized active release")
    if mode == "candidate" and not eligible:
        raise ValueError("Strict candidate mode denied: fixture ineligible")
    selected = "candidate" if mode != "maxmind" and eligible else "maxmind"
    digest = other if selected == "candidate" else base_digest
    if selected == "candidate" or current == other:
        if hashes(root / "releases" / other) != fixture["files"]:
            raise ValueError("Candidate surrogate integrity mismatch")
    return {
        "requested_mode": mode, "selected_mode": selected, "from": current,
        "to": digest, "changed": current != digest,
        "fallback_reason": "fixture_ineligible" if mode == "auto" and not eligible else None,
        "promotion_authorized": False,
    }


def apply(config, store, fixture, mode="maxmind", *, eligible=False):
    start = time.monotonic()
    decision = plan(config, store, fixture, mode, eligible=eligible)
    decision["plan_seconds"] = round(time.monotonic() - start, 3)
    start_switch = time.monotonic()
    if decision["changed"]:
        switched = journal.switch(config, decision["to"])
        if any(switched[k] != decision[k] for k in ("from", "to", "changed")):
            raise ValueError("Unexpected transaction result")
    if rb.output_snapshot(config, "geoip")["geoip.dat"] != decision["to"]:
        raise ValueError("Mode postcondition failed")
    decision["switch_seconds"] = round(time.monotonic() - start_switch, 3)
    decision["elapsed_seconds"] = round(time.monotonic() - start, 3)
    return decision


def rehearsal(config, parent, target, *, protect_baseline=False):
    evidence = {}
    def exercise(local, digest):
        root = journal.root_for(local)
        store = root.parent / "baseline-store"
        if not evidence:
            store.mkdir(mode=0o700)
            (store / "releases").mkdir(mode=0o700)
            pin = baseline.pin_active(local, store)
            rb.release(root, digest, local)
            fixture = {"sha256": digest, "files": hashes(root / "releases" / digest)}
            default = plan(local, store, fixture)
            if default["changed"] or default["selected_mode"] != "maxmind":
                raise ValueError("Default must retain MaxMind")
            try:
                plan(local, store, fixture, "candidate", eligible=False)
            except ValueError as exc:
                if str(exc) != "Strict candidate mode denied: fixture ineligible":
                    raise
            else:
                raise ValueError("Strict candidate was unexpectedly permitted")
            activated = apply(local, store, fixture, "candidate", eligible=True)
            evidence.update(baseline_sha256=pin["sha256"], surrogate=fixture,
                            default_maxmind=True, strict_denial=True, activation=activated)
            if protect_baseline:
                retained = deepcopy(local)
                retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
                # Force the inactive baseline outside the ordinary newest set.
                now = max(time.time_ns(), (root / "releases" / pin["sha256"]).stat().st_mtime_ns,
                          (root / "releases" / digest).stat().st_mtime_ns) + 1
                os.utime(root / "releases" / digest, ns=(now, now))
                first = retention.run(retained, now_ns=now, protect_baseline=True)
                later = retention.run(retained, now_ns=now + 49 * 3600 * 10**9,
                                      protect_baseline=True)
                if first or later or hashes(root / "releases" / pin["sha256"]) != pin["files"]:
                    raise ValueError("Hot baseline retention failed")
                evidence["retention"] = {"hot_baseline_preserved": True,
                                         "simulated_hours": 49, "removed": later}
            return dict(activated)
        fallback = apply(local, store, evidence["surrogate"], "auto", eligible=False)
        if fallback["to"] != digest or fallback["selected_mode"] != "maxmind" or fallback["fallback_reason"] != "fixture_ineligible":
            raise ValueError("Unexpected auto decision")
        evidence["fallback"] = fallback
        return dict(fallback)
    result = rb.rehearse(config, parent, target, switch=exercise)
    result["scope"] = "isolated-hot-baseline-retention" if protect_baseline else "isolated-mode-policy"
    result["controller"] = evidence
    return result


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="known historical MaxMind SHA256, surrogate only")
    parser.add_argument("--protect-baseline", action="store_true", help="exercise isolated retention before fallback")
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text(encoding="utf-8"))
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, Path("/root"), args.target, protect_baseline=args.protect_baseline)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Mode rehearsal rejected: {exc}\n")


if __name__ == "__main__":
    main()
