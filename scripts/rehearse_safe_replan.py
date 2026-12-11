#!/usr/bin/env python3
"""Read-only planning rehearsal on a copy of independently accepted PR65 evidence."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

import safe_replan as planner
import integrated_disposition as d
import rehearse_integrated_preparation as r
from split_publication_locks import SplitLocks

rb, life = r.rb, r.life


def rehearsal(config, report_path, expected_report_sha, parent):
    report_path = Path(report_path)
    life.journal.file_hash(report_path)
    raw = report_path.read_bytes()
    if d.digest(raw) != expected_report_sha:
        raise ValueError("PR65 report SHA256 mismatch")
    report = json.loads(raw)
    if (report.get("scope") != "isolated-stale-intent-disposition"
            or report.get("scenario") != "stale-intent-disposition"
            or not all(report.get(k) is True for k in (
                "source_unchanged", "public_unchanged", "prepared_unchanged",
                "exact_intent_archived"))
            or not all(report.get(k) is False for k in (
                "rebuild_invoked", "module_render_invoked", "production_integration",
                "promotion_authorized"))
            or report["result"]["intent_clear"] is not True
            or report["repeat"]["already_disposed"] is not True):
        raise ValueError("Expected accepted PR65 report")
    source = Path(report["workspace"])
    origin = Path(report["source_workspace"])
    for path, prefix in ((source, "mmu-stale-disposition-"),
                         (origin, "mmu-concurrent-build-")):
        if path.parent != parent or path.resolve() != path or not path.name.startswith(prefix):
            raise ValueError("Unsafe source workspace path")
        life.journal.private_dir(path)
    intent_sha = report["result"]["intent_sha256"]
    archive_sha = report["result"]["archive_sha256"]
    if (not rb.DIGEST.fullmatch(intent_sha) or not rb.DIGEST.fullmatch(archive_sha)
            or report["repeat"]["archive_sha256"] != archive_sha):
        raise ValueError("Invalid disposition identity")
    archive = source / "coordination" / ("disposed-" + intent_sha + ".json")
    if str(archive) != report["result"]["archive"] or d.digest(d.read_private(archive)) != archive_sha:
        raise ValueError("Disposition archive differs from accepted report")
    before = r.evidence_tools.snapshot_files(source)
    origin_before = r.evidence_tools.snapshot_files(origin)
    rb.require_space(config, "before safe replan fixture copy",
                     [(parent, sum((source / n).stat().st_size for n in before) + rb.MIB)])
    # Keep the existing PR65 cache-origin verifier's isolated clone prefix.
    work = Path(tempfile.mkdtemp(prefix="mmu-stale-disposition-replan-", dir=parent))
    shutil.copytree(source, work, dirs_exist_ok=True, symlinks=True)
    if r.evidence_tools.snapshot_files(work) != before:
        raise ValueError("Safe replan copy differs")
    local = life.independent_config(config, work)
    locks = SplitLocks(local, work / "baseline-store")
    # Explicitly select a historical, frozen input set. This is not a
    # claim of freshness against today's upstream or production inputs.
    snap = source / "prepared-inputs"
    args = (intent_sha, archive_sha, snap, config, snap / "module-sources")
    kwargs = {"builder": snap / "converter", "cache_origin": origin / "independent-cache"}
    started = time.monotonic()
    with locks.lock("prepare"), r.dat_verification_scope():
        proposal = planner.plan(locks, *args, **kwargs)
        repeated = planner.validate_plan(locks, proposal, *args, **kwargs)
    if (repeated != proposal or proposal["endpoint"] != report["result"]["endpoint"]
            or proposal["token"]["generation"] != report["generation"]
            or proposal["token"]["geoip"]["geoip.dat"] != report["geoip"]
            or proposal["token"]["module"]["module.txt"] != report["module"]):
        raise ValueError("Plan differs from accepted endpoint")
    if (r.evidence_tools.snapshot_files(work) != before
            or r.evidence_tools.snapshot_files(source) != before
            or r.evidence_tools.snapshot_files(origin) != origin_before
            or report_path.read_bytes() != raw):
        raise ValueError("Planning changed source, clone or report")
    return {"schema_version": 1, "scope": "isolated-safe-replan-planning",
            "source_report_sha256": expected_report_sha, "source_workspace": str(source),
            "workspace": str(work), "input_scope": "frozen-pr65-inputs",
            "current_upstream_verified": False, "proposal": proposal,
            "proposal_sha256": d.digest(r._json_bytes(proposal)),
            "repeat_identical": True, "workspace_unchanged": True,
            "source_unchanged": True, "origin_unchanged": True,
            "publication_invoked": False, "rebuild_invoked": False,
            "module_render_invoked": False, "production_integration": False,
            "planning_seconds": round(time.monotonic() - started, 3)}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    args = parser.parse_args()
    base = Path("/opt/maxmind-updater")
    with rb.LOCK.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = yaml.safe_load((base / "config.yaml").read_text())
        with redirect_stdout(sys.stderr):
            report = rehearsal(config, args.report, args.report_sha256, Path("/root"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
