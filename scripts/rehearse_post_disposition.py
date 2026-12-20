#!/usr/bin/env python3
"""Read-only planning on the original, hash-selected PR70/71/72 workspace."""
import argparse
from contextlib import contextmanager, redirect_stdout
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import time

import post_disposition as fresh
from split_publication_locks import SplitLocks

r, d, life, rb = fresh.r, fresh.d, fresh.life, fresh.r.rb
SCOPES = ("isolated-outer-nested-disposition", "isolated-outer-disposition-idempotency",
          "isolated-outer-boundary-disposition")


@contextmanager
def _locked(path, *, private=True):
    """Linux flock over an existing inode, including on read-only mounts."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_nlink != 1 or st.st_mode & (0o077 if private else 0o022)):
            raise ValueError("Unsafe existing lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(st, path.lstat()):
            raise ValueError("Lock replaced")
        yield
        if not os.path.samestat(st, path.lstat()):
            raise ValueError("Lock replaced during planning")
    finally:
        os.close(fd)


class EvidenceLocks(SplitLocks):
    """Reuse the state verifier without creating lock files or coordination data."""

    def __init__(self, config, store):
        root = life.isolated_root(config, store)
        self.directory = root.parent / "coordination"
        life.journal.private_dir(self.directory)
        self.config, self.store = config, store
        self.generation = self.directory / "generation.json"
        self._held, self._pid = set(), os.getpid()

    @contextmanager
    def lock(self, name):
        if (os.getpid() != self._pid or name not in ("prepare", "publication")
                or name in self._held or (name == "prepare" and self._held)):
            raise ValueError("Invalid evidence lease")
        with _locked(self.directory / (name + ".lock")):
            self._held.add(name)
            try:
                yield
            finally:
                self._held.remove(name)


def _paths(report, parent):
    old = report["proposal"]
    inputs = old["inputs"]
    work, source = Path(report["workspace"]), Path(report["source_workspace"])
    prior = Path(inputs["source"]).parent
    origin = Path(inputs["cache_origin"]).parent
    paths = (work, source, prior, origin)
    for path, prefix in zip(paths, ("mmu-stale-disposition-execution-", "mmu-stale-disposition-replan-",
                                    "mmu-stale-disposition-", "mmu-concurrent-build-")):
        if path.parent != parent or path.resolve() != path or not path.name.startswith(prefix):
            raise ValueError("Unsafe evidence workspace")
        life.journal.private_dir(path)
    snap = prior / "prepared-inputs"
    if (len(set(paths)) != 4 or old["workspace"] != str(work)
            or inputs["source"] != str(snap) or inputs["builder"] != str(snap / "converter")
            or inputs["module_sources"] != str(snap / "module-sources")
            or inputs["cache_origin"] != str(origin / "independent-cache")):
        raise ValueError("Unexpected frozen source identity")
    return paths


def rehearsal(config, report_path, expected_report_sha, parent):
    report_path = Path(report_path)
    if (report_path.resolve() != report_path or report_path.stat().st_size > 8 * 1024**2
            or life.journal.file_hash(report_path) != expected_report_sha):
        raise ValueError("Invalid report or SHA256 mismatch")
    raw = report_path.read_bytes()
    if d.digest(raw) != expected_report_sha:
        raise ValueError("Source report changed")
    report = json.loads(raw)
    result = report["result"]
    disposition = result["disposition"]
    if (type(report.get("schema_version")) is not int or report["schema_version"] != 1
            or report.get("scope") not in SCOPES or report.get("input_scope") != "frozen-pr65-inputs"
            or report.get("current_upstream_verified") is not False
            or not all(report.get(k) is True for k in (
                "source_unchanged", "prior_unchanged", "origin_unchanged", "cache_inputs_module_unchanged"))
            or not all(result.get(k) is True for k in ("intent_clear", "publication_unchanged"))
            or not all(result.get(k) is False for k in (
                "rebuild_invoked", "module_render_invoked", "promotion_authorized", "production_integration"))
            or result.get("crash", result).get("sigkill_exitcode") != -9):
        raise ValueError("Expected accepted isolated disposition report")
    paths = _paths(report, parent)
    work, source, prior, origin = paths
    local = life.independent_config(config, work)
    locks = EvidenceLocks(local, work / "baseline-store")
    old = report["proposal"]
    old_sha = d.digest(r._json_bytes(old))
    original = {**old, "workspace": str(source)}
    crash = result.get("crash", result)
    is_boundary = report["scope"] == "isolated-outer-boundary-disposition"
    selected_receipt = (disposition.get("receipt_sha256") or disposition.get("active_sha256")
                        or disposition.get("scratch_sha256"))
    if (report["accepted_proposal_sha256"] != d.digest(r._json_bytes(original))
            or is_boundary != ("crash" in result) or crash["case"] != result["case"]
            or result["old_plan_rejected"] is not (result["case"] != "admission-scratch")
            or (is_boundary and (result["retry_read_only"] is not True or crash["rejected"] is not True))
            or crash["receipt_sha256"] != selected_receipt
            or d.digest(r._json_bytes(crash["receipt"])) != selected_receipt
            or crash["receipt"]["proposal_sha256"] != old_sha):
        raise ValueError("Source proposal or interrupted receipt mismatch")
    snap = prior / "prepared-inputs"
    args = (disposition, old_sha, old["intent_sha256"], old["archive_sha256"],
            snap, config, snap / "module-sources")
    kwargs = {"builder": snap / "converter", "cache_origin": origin / "independent-cache"}
    started = time.monotonic()
    with locks.lock("prepare"):
        before = {p: r.evidence_tools.snapshot_files(p) for p in paths}
        proposal = fresh.plan(locks, *args, **kwargs)
        fresh.validate_plan(locks, proposal, *args, **kwargs)
        if (r._json_bytes(proposal["token"]) != r._json_bytes(result["state"])
                or proposal["token"]["generation"] != result["generation"]):
            raise ValueError("Accepted report state differs from verified publication")
        if (any(r.evidence_tools.snapshot_files(p) != before[p] for p in paths)
                or report_path.read_bytes() != raw or locks.capture() != proposal["token"]):
            raise ValueError("Evidence changed during planning")
    return {"schema_version": 1, "scope": "isolated-post-disposition-planning",
            "case": result["case"], "source_report_sha256": expected_report_sha,
            "source_workspace": str(work), "workspace": str(work),
            "proposal": proposal, "proposal_sha256": d.digest(r._json_bytes(proposal)),
            "input_scope": "frozen-pr65-inputs", "current_upstream_verified": False,
            "repeat_identical": True, "workspace_unchanged": True, "source_unchanged": True,
            "prior_unchanged": True, "origin_unchanged": True, "publication_invoked": False,
            "rebuild_invoked": False, "module_render_invoked": False,
            "production_integration": False, "promotion_authorized": False,
            "planning_seconds": round(time.monotonic() - started, 3)}


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    args = parser.parse_args()
    with _locked(rb.LOCK, private=False), redirect_stdout(sys.stderr):
        config = yaml.safe_load(Path("/opt/maxmind-updater/config.yaml").read_text())
        result = rehearsal(config, args.report, args.report_sha256, Path("/root"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
