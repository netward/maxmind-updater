#!/usr/bin/env python3
"""Emergency fallback after killed journal or retention, isolated historical fixture."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import isolated_publication_lifecycle as life
import rehearse_rotation_crash as evidence_tools
import rehearse_retention_crash as deletion
from geobase_release import dat_verification_scope

rb, mode, baseline, journal, retention = life.rb, life.mode, life.baseline, life.journal, life.retention
CASES = ("journal-rollback", "retention-partial")


def exercise(config, store, fixture, obsolete, case):
    if case not in CASES:
        raise ValueError("Unknown emergency case")
    root = life.isolated_root(config, store)
    pin = baseline.inspect(config, store)
    digest, surrogate = pin["sha256"], fixture["sha256"]
    if len({digest, surrogate, obsolete}) != 3 or rb.output_snapshot(config, "geoip")["geoip.dat"] != surrogate:
        raise ValueError("Expected active surrogate, pin and obsolete baseline")
    cold = evidence_tools.snapshot_files(store)
    cache = root.parent / "independent-cache"
    cache_before = evidence_tools.snapshot_files(cache) if rb.present(cache) else None
    module = rb.output_snapshot(config, "module")
    config = deepcopy(config)
    if case == "journal-rollback":
        # Interrupt an attempted B->A switch before latest.json commit.
        journal.kill_at(config, obsolete, "version.json")
        if not rb.present(root / journal.PENDING):
            raise ValueError("Expected pending publication journal")
    else:
        config["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        now = max(time.time_ns(), *(p.stat().st_mtime_ns for p in (root / "releases").iterdir())) + deletion.HOUR
        os.utime(root / "releases" / surrogate, ns=(now, now))
        if retention.run(config, now_ns=now, protect_baseline=True, transactional=True):
            raise ValueError("First retention observation deleted a release")
        deletion.kill_at(config, now + 49 * deletion.HOUR, "delete-partial")
        if not retention.deletion_pending(root):
            raise ValueError("Expected pending retention")
        # Recovery must work even when scheduled cleanup is disabled.
        config["retention"]["enabled"] = False
    print("Emergency fallback after " + case, flush=True)
    start = time.monotonic()
    with dat_verification_scope() as stats:
        result = life.fallback(config, store, fixture)
    elapsed = round(time.monotonic() - start, 3)
    recovered = result["startup"]
    expected_journal = {"action": "rollback" if case == "journal-rollback" else "none",
                        "sha256": surrogate}
    if (recovered["journal"] != expected_journal or recovered["handoff"] is not None or
            recovered["deletion_pending"] != (case == "retention-partial") or
            recovered["deletion_recovered"] != int(case == "retention-partial") or
            result["decision"]["from"] != surrogate or result["decision"]["to"] != digest or
            result["decision"]["selected_mode"] != "maxmind" or not result["decision"]["changed"] or
            result["build_invoked"] or result["new_prune_invoked"] or not result["module_unchanged"] or
            stats["hits"] <= 0 or stats["calls"] != stats["parses"] + stats["hits"]):
        raise ValueError("Emergency fallback recovery mismatch")
    if (rb.present(root / "releases" / obsolete) != (case == "journal-rollback") or
            baseline.inspect(config, store) != pin or
            retention.protected_baseline(root) != digest or
            rb.output_snapshot(config, "geoip")["geoip.dat"] != digest or
            rb.output_snapshot(config, "module") != module or
            evidence_tools.snapshot_files(store) != cold or
            (evidence_tools.snapshot_files(cache) if rb.present(cache) else None) != cache_before or
            mode.hashes(root / "releases" / surrogate) != fixture["files"]):
        raise ValueError("Emergency fallback final audit mismatch")
    retention.assert_no_handoff(root)
    retention.assert_no_deletion(root)
    journal.reject_orphans(root)
    if rb.present(root / journal.PENDING):
        raise ValueError("Publication journal not cleared")
    before = evidence_tools.snapshot_files(root)
    repeat = life.fallback(config, store, fixture)
    if (repeat["startup"]["journal"] != {"action": "none", "sha256": digest} or
            repeat["startup"]["deletion_recovered"] or repeat["startup"]["deletion_pending"] or
            repeat["decision"]["changed"] or repeat["decision"]["to"] != digest or
            repeat["build_invoked"] or repeat["new_prune_invoked"] or
            evidence_tools.snapshot_files(root) != before):
        raise ValueError("Repeated fallback was not a bytewise no-op")
    return {"case": case, "signal": "SIGKILL", "pin": digest, "surrogate": surrogate,
            "obsolete": obsolete, "elapsed_seconds": elapsed, "verification": stats,
            "fallback": result, "repeat": repeat, "cold_unchanged": True,
            "module_unchanged": True, "cache_unchanged": True, "journal_clear": True,
            "retention_clear": True, "idempotent": True,
            "old_hot_removed": case == "retention-partial", "promotion_authorized": False}


def rehearsal(config, evidence, parent, case):
    if case not in CASES or evidence.resolve() != evidence or not evidence.name.startswith("mmu-public-rollback-"):
        raise ValueError("Expected canonical historical evidence and known case")
    before = evidence_tools.snapshot_files(evidence)
    live = {k: rb.output_snapshot(config, k) for k in ("geoip", "module")}
    original = deepcopy(config)
    original["paths"]["output_geoip_path"] = str(evidence / "geobase/geoip.dat")
    pin = baseline.inspect(original, evidence / "baseline-store")
    old = [p.name for p in (evidence / "baseline-store/releases").iterdir()
           if rb.DIGEST.fullmatch(p.name) and p.name != pin["sha256"]]
    others = [p.name for p in (evidence / "geobase/releases").iterdir()
              if rb.DIGEST.fullmatch(p.name) and p.name not in [pin["sha256"], *old]]
    if len(old) != 1 or len(others) != 1:
        raise ValueError("Expected historical A/B/C")
    rb.require_space(config, "before emergency fixture copy", [(parent, sum(
        (evidence / name).stat().st_size for name in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-emergency-recovery-", dir=parent))
    for name in ("geobase", "baseline-store", "independent-cache"):
        shutil.copytree(evidence / name, work / name)
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(work / "geobase/geoip.dat")
    root, store = work / "geobase", work / "baseline-store"
    fixture = {"sha256": others[0], "files": mode.hashes(root / "releases" / others[0])}
    mode.apply(local, store, fixture, "candidate", eligible=True)
    result = exercise(local, store, fixture, old[0], case)
    if evidence_tools.snapshot_files(evidence) != before or any(
            rb.output_snapshot(config, k) != v for k, v in live.items()):
        raise ValueError("Source or evidence changed")
    return {"schema_version": 1, "scope": "isolated-emergency-recovery",
            "workspace": str(work), "source_unchanged": True, "evidence_unchanged": True,
            "lock_wait_included": False, **result}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    args = parser.parse_args()
    try:
        with rb.LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
            with redirect_stdout(sys.stderr):
                result = rehearsal(config, args.evidence, Path("/root"), args.case)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Emergency recovery rejected: {exc}\n")


if __name__ == "__main__":
    main()
