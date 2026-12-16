#!/usr/bin/env python3
"""Execute a freshly revalidated proposal in a clone of accepted PR66 evidence."""
import argparse
from contextlib import redirect_stdout
import fcntl
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

import safe_replan_execution as execution
import safe_replan as planner
import integrated_disposition as d
import rehearse_integrated_preparation as r
from split_publication_locks import SplitLocks

rb, life = r.rb, r.life


def rehearsal(config, report_path, expected_report_sha, parent, *, runner=None):
    report_path = Path(report_path)
    life.journal.file_hash(report_path)
    raw = report_path.read_bytes()
    if d.digest(raw) != expected_report_sha:
        raise ValueError("PR66 report SHA256 mismatch")
    report = json.loads(raw)
    if (report.get("scope") != "isolated-safe-replan-planning"
            or report.get("input_scope") != "frozen-pr65-inputs"
            or report.get("current_upstream_verified") is not False
            or not all(report.get(k) is True for k in (
                "repeat_identical", "workspace_unchanged", "source_unchanged", "origin_unchanged"))
            or not all(report.get(k) is False for k in (
                "publication_invoked", "rebuild_invoked", "module_render_invoked",
                "production_integration"))):
        raise ValueError("Expected accepted planning report")
    accepted = report["proposal"]
    if d.digest(r._json_bytes(accepted)) != report["proposal_sha256"]:
        raise ValueError("PR66 proposal SHA256 mismatch")
    source = Path(report["workspace"])
    prior = Path(report["source_workspace"])
    origin = Path(accepted["inputs"]["cache_origin"]).parent
    for path, prefix in ((source, "mmu-stale-disposition-replan-"),
                         (prior, "mmu-stale-disposition-"),
                         (origin, "mmu-concurrent-build-")):
        if path.parent != parent or path.resolve() != path or not path.name.startswith(prefix):
            raise ValueError("Unsafe accepted workspace")
        life.journal.private_dir(path)
    if len({source, prior, origin}) != 3 or accepted["workspace"] != str(source):
        raise ValueError("Unexpected planning identity")
    snap = prior / "prepared-inputs"
    if (accepted["inputs"]["source"] != str(snap)
            or accepted["inputs"]["module_sources"] != str(snap / "module-sources")
            or accepted["inputs"]["builder"] != str(snap / "converter")
            or accepted["inputs"]["cache_origin"] != str(origin / "independent-cache")):
        raise ValueError("Unexpected selected historical input paths")
    before = r.evidence_tools.snapshot_files(source)
    prior_before = r.evidence_tools.snapshot_files(prior)
    origin_before = r.evidence_tools.snapshot_files(origin)
    rb.require_space(config, "before safe replan execution copy",
                     [(parent, sum((source / n).stat().st_size for n in before) + rb.MIB)])
    work = Path(tempfile.mkdtemp(prefix="mmu-stale-disposition-execution-", dir=parent))
    shutil.copytree(source, work, dirs_exist_ok=True, symlinks=True)
    if r.evidence_tools.snapshot_files(work) != before:
        raise ValueError("Execution clone differs")
    local = life.independent_config(config, work)
    locks = SplitLocks(local, work / "baseline-store")
    args = (accepted["intent_sha256"], accepted["archive_sha256"], snap, config, snap / "module-sources")
    kwargs = {"builder": snap / "converter", "cache_origin": origin / "independent-cache"}
    started = time.monotonic()
    with locks.lock("prepare"), r.dat_verification_scope():
        proposal = planner.plan(locks, *args, **kwargs)
        # Replanning is explicit: the old proposal is bound to another
        # workspace and cannot itself be executed on this clone.
        if proposal != {**accepted, "workspace": str(work)}:
            raise ValueError("Fresh execution proposal differs from accepted planning")
        sha = d.digest(r._json_bytes(proposal))
        if runner is None:
            result = execution.execute(locks, proposal, sha, *args, **kwargs)
    if runner is not None:
        # No inherited preparation lease across fork; runner owns fresh locks.
        result = runner(locks, proposal, sha, *args, **kwargs)
    after = r.evidence_tools.snapshot_files(work)
    if any(r.evidence_tools.snapshot_files(path) != expected for path, expected in (
            (source, before), (prior, prior_before), (origin, origin_before))):
        raise ValueError("Execution changed original evidence")
    if report_path.read_bytes() != raw:
        raise ValueError("Planning report changed")
    for prefix in ("independent-cache/", "prepared-inputs/", "prepared-module/"):
        if {k:v for k,v in after.items() if k.startswith(prefix)} != {
                k:v for k,v in before.items() if k.startswith(prefix)}:
            raise ValueError("Execution modified preserved prepared data")
    if not proposal["operations"] and after != before:
        raise ValueError("Audit-only execution changed workspace")
    return {"schema_version": 1, "scope": "isolated-safe-replan-execution",
            "source_report_sha256": expected_report_sha, "source_workspace": str(source),
            "workspace": str(work), "accepted_proposal_sha256": report["proposal_sha256"],
            "proposal": proposal, "result": result, "source_unchanged": True,
            "prior_unchanged": True, "origin_unchanged": True,
            "cache_inputs_module_unchanged": True, "input_scope": "frozen-pr65-inputs",
            "current_upstream_verified": False,
            "execution_seconds": round(time.monotonic() - started, 3)}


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
