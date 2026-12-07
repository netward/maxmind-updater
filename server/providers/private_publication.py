#!/usr/bin/env python3
"""Exercise controlled publication in a private channel, never production.

MaxMind mode is independent of every extra provider. Candidate mode requires
a fresh managed generation and explicit RPKI filtering. Standard manifests
and immutable releases are used so clients can be tested locally.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import tempfile
import re
import sys
import subprocess
import sqlite3

import yaml
from build_candidate import (count, difference, read_dat, snapshot_hashes,
                             union, write_build)
from compare_providers import matcher, maxmind
from fetch_providers import private_dir
from geobase_release import inspect_dat, publish, sha256, ReleaseError
from build_cache import output_snapshot
from maxmind_data import country_source
from managed_candidate import prepared_candidate, settings as candidate_settings
from sync_providers import settings as sync_settings, regular, current_generation, store, freshness
from rpki_guard import load_vrps

BUILDER = Path("/usr/local/bin/geoip")
LOCK = Path("/run/lock/maxmind-updater.lock")


def private_root(root):
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Unsafe private publication root")
    root = root.resolve()
    for path in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if root == path or path in root.parents:
            raise ValueError("Publication rehearsal requires a separate private root")
    return private_dir(root)


def configured_groups(config):
    if country_source(config) != "maxmind":
        raise ValueError("Private publication requires MaxMind Country CSV")
    groups = config.get("groups", {})
    if not isinstance(groups, dict) or not groups:
        raise ValueError("No explicitly configured groups")
    for tag in groups:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", tag) or re.fullmatch(r"[a-z]{2}", tag) or tag == "private":
            raise ValueError("Unsafe or reserved ASN tag")
    return groups


def baseline_build(base, config, builder, stage):
    groups = configured_groups(config)
    classify = matcher(groups)
    ranges = {tag: {} for tag in groups}
    for family in (4, 6):
        print(f"Building independent MaxMind baseline IPv{family}", flush=True)
        selected = {tag: [] for tag in groups}
        seen = False
        for a, b, (_, tags) in maxmind(base, family, "asn", classify):
            seen = True
            for tag in tags:
                selected[tag].append((a, b))
        if not seen:
            raise ValueError("Empty MaxMind ASN snapshot")
        for tag in groups:
            ranges[tag][family] = union(selected[tag])
    return write_build(stage / "baseline", base, config, ranges, builder, "geoip.dat")


def candidate_gate(config):
    enabled, _ = candidate_settings(config)
    if (not enabled or not sync_settings(config)[0]
            or config.get("candidate_build", {}).get("rpki_mode") not in ("reject_invalid", "require_valid")):
        raise ValueError("Candidate selection requires managed synchronized evidence and active RPKI policy")


def verify_candidate(bundle, base, config, builder, vrp_path, generation, now=None, *, vrps=None):
    """Independently verify binary differences, provenance and current VRP digest."""
    now = now or datetime.now(timezone.utc)
    report_path = regular(bundle / "candidate-report.json")
    if report_path.stat().st_size > 4 * 1024**2:
        raise ValueError("Candidate report too large")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    options = config["candidate_build"]
    mode = options["rpki_mode"]
    if vrps is None:
        vrps = load_vrps(vrp_path, options.get("rpki_max_age_hours", 24), now)
    if (report.get("schema_version") != 1
            or report.get("policy") != "missing-maxmind-asn-dual-bgp-private"
            or report.get("maxmind_files_sha256") != snapshot_hashes(base)
            or report.get("builder_sha256") != sha256(builder)
            or report.get("groups") != configured_groups(config)
            or report.get("rpki", {}).get("mode") != mode
            or report.get("rpki", {}).get("vrp_sha256") != vrps.digest
            or report.get("rpki", {}).get("generated") != vrps.generated):
        raise ValueError("Candidate provenance or RPKI mismatch")
    if freshness(generation, config, now):
        raise ValueError("Provider evidence expired during candidate preparation")
    expected_sources = {}
    for filename, record in generation["files"].items():
        key = "ipinfo" if filename == "ipinfo.sqlite3" else filename.removesuffix(".sqlite3")
        expected_sources[key] = {k: record[k] for k in ("source", "input_sha256", "checksum_matched")}
    if report.get("sources") != expected_sources:
        raise ValueError("Candidate evidence provenance mismatch")
    old_path, new_path = (regular(bundle / name) for name in
                          ("geoip-baseline.dat", "geoip-candidate.dat"))
    if (sha256(old_path) != report.get("baseline_sha256")
            or sha256(new_path) != report.get("candidate_sha256")):
        raise ValueError("Candidate DAT checksum mismatch")
    old, new = read_dat(old_path), read_dat(new_path)
    if old.keys() != new.keys() or not set(config["groups"]).issubset(old):
        raise ValueError("Candidate tags differ")
    actual = {}
    for tag in old:
        actual[tag] = {}
        for f in (4, 6):
            a, b = old[tag][f], new[tag][f]
            removed, added = difference(a, b), difference(b, a)
            if removed or (added and tag not in config["groups"]):
                raise ValueError("Unexpected candidate coverage change")
            if added and "private" in old and difference(added, old["private"][f]) != added:
                raise ValueError("Candidate overlaps PRIVATE")
            if tag in config["groups"]:
                limit = int(report["selection"][str(f)][tag]["ripe-ris"])
                if count(added) != limit:
                    raise ValueError("Candidate differs from accepted evidence")
            actual[tag][str(f)] = {"baseline": str(count(a)), "added": str(count(added)),
                                   "removed": "0", "candidate": str(count(b))}
    if report.get("coverage") != actual:
        raise ValueError("Candidate coverage report mismatch")
    return new_path


def validate_previous_coverage(previous, dat, config):
    """Compare address counts, not serialized CIDR fragmentation.

    This is a regression guard across snapshots, distinct from the exact
    candidate-vs-current-baseline proof. A baseline switch may remove
    previously approved additions. Apply the configured drop limit per family.
    """
    from decimal import Decimal
    limit = Decimal(str(config.get("build", {}).get("max_group_drop_percent", 85)))
    if not limit.is_finite() or not 0 <= limit <= 100:
        raise ValueError("Invalid max_group_drop_percent")
    numerator, denominator = limit.as_integer_ratio()
    old, new = read_dat(previous), read_dat(dat)
    for tag in config["groups"]:
        if tag not in old or tag not in new:
            raise ValueError(f"Missing group in coverage regression check: {tag}")
        for family in (4, 6):
            before, after = count(old[tag][family]), count(new[tag][family])
            if before and (before - after) * 100 * denominator > before * numerator:
                raise ValueError(f"ASN group {tag} IPv{family} address coverage shrank "
                                 f"from {before} to {after} (limit: {limit}% drop)")


def select_and_publish(dat, config, channel, stage):
    """Use the existing release protocol in a restricted directory only."""
    # Do not accept an arbitrary output path from YAML or CLI.
    root = private_dir(channel)
    releases = root / "releases"
    if releases.is_symlink() or (releases.exists() and not releases.is_dir()):
        raise ValueError("Unsafe private release store")
    for name in ("latest.json", "geoip.dat", "geoip.dat.bak",
                 "geoip.dat.sha256", "version.json"):
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("Unsafe private publication endpoint")
    local = deepcopy(config)
    output = root / "geoip.dat"
    local.setdefault("paths", {})["output_geoip_path"] = str(output)
    local.setdefault("build", {}).update(write_sha256=True, write_version_json=True)
    counts = inspect_dat(dat)
    report = stage / "publication-report.json"
    report.write_text(json.dumps({tag: {"cidr_count": counts[tag]}
                                  for tag in config["groups"]}), encoding="utf-8")
    digest = sha256(dat)
    existing = releases / digest
    if existing.is_symlink() or (existing.exists() and not existing.is_dir()):
        raise ValueError("Unsafe selected immutable release")
    if existing.exists():
        from release_retention import validate_manifest
        for name in ("geoip.dat", "geoip.dat.sha256", "manifest.json", "report.json"):
            regular(existing / name)
        manifest = validate_manifest(existing / "manifest.json", "releases", "geoip.dat", "geoip", digest)
        if (sha256(existing / "geoip.dat") != digest
                or (existing / "geoip.dat.sha256").read_text() != digest + "\n"
                or manifest["size_bytes"] != dat.stat().st_size):
            raise ValueError("Selected immutable release damaged")
    if (root / "latest.json").exists():
        output_snapshot(local, "geoip")
        if sha256(output) == digest:
            print("Private publication unchanged; keeping active release", flush=True)
            return json.loads((root / "latest.json").read_text())
        validate_previous_coverage(output, dat, config)
    # The private channel has its own address-coverage gate above.
    # Do not let the generic serialized CIDR-count gate reject an equivalent
    # or expanded set. All other publisher validation remains in effect.
    local["build"]["max_group_drop_percent"] = 100
    manifest = publish(dat, output, local, report)
    output_snapshot(local, "geoip")
    return manifest


def run(base, root, config, mode, builder=BUILDER):
    root = private_root(root)
    base, builder = base.resolve(), builder.resolve()
    if not builder.is_file() or not os.access(builder, os.X_OK):
        raise ValueError("Missing executable GeoIP builder")
    configured_groups(config)
    if mode not in ("maxmind", "candidate", "auto"):
        raise ValueError("Invalid publication mode")
    channel = private_dir(root / "publication")
    before = snapshot_hashes(base)
    builder_hash = sha256(builder)

    def commit(dat, stage, actual_mode):
        if snapshot_hashes(base) != before or sha256(builder) != builder_hash:
            raise ValueError("Publication inputs changed during preparation")
        manifest = select_and_publish(dat, config, channel, stage)
        from private_retention import pin_baseline, maintain
        if actual_mode == "maxmind":
            pin_baseline(root, manifest["sha256"])
        maintain(root, config, candidates=False)
        print(f"Private {mode} release selected: {manifest['sha256']}", flush=True)
        return manifest

    with tempfile.TemporaryDirectory(prefix=".publication-", dir=root) as tmp:
        stage = Path(tmp)
        if mode == "maxmind":
            return commit(baseline_build(base, config, builder, stage), stage, "maxmind")
        committing = False
        try:
            candidate_gate(config)
            if builder != BUILDER.resolve():
                raise ValueError("Candidate mode requires the managed GeoIP converter")
            # Provider lease remains held through the private release commit.
            with prepared_candidate(base, root, config) as bundle:
                _, generation = current_generation(store(root))
                if generation is None:
                    raise ValueError("Missing synchronized generation")
                if config.get("candidate_build", {}).get("rpki_source") == "routinator_snapshot":
                    from rpki_snapshot import leased_snapshot
                    with leased_snapshot(root, config) as (_, _, vrps, _):
                        dat = verify_candidate(bundle, base, config, builder, None, generation, vrps=vrps)
                        committing = True
                        return commit(dat, stage, "candidate")
                dat = verify_candidate(bundle, base, config, builder, root / "vrps.json", generation)
                committing = True
                return commit(dat, stage, "candidate")
        except InterruptedError:
            raise
        except (ValueError, KeyError, TypeError, OSError, ReleaseError,
                sqlite3.Error, subprocess.SubprocessError) as exc:
            if mode != "auto" or committing:
                raise
            # Preparation failed before any publication write. Do not retry
            # publication after a partial commit or mask unexpected exceptions.
            print(f"Private candidate preparation failed ({type(exc).__name__}); "
                  "falling back to independent MaxMind", flush=True)
            result = commit(baseline_build(base, config, builder, stage), stage, "maxmind")
            print(f"Private fallback selected: {result['sha256']}", flush=True)
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("/opt/maxmind-updater"))
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--mode", choices=("maxmind", "candidate", "auto"), required=True)
    args = parser.parse_args()
    try:
        # Same lock as the normal updater, so MaxMind CSV cannot be refreshed
        # while this command consumes it. No production output is touched.
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load((args.base / "config.yaml").read_text())
            run(args.base, args.root, config, args.mode)
    except (ValueError, KeyError, TypeError, OSError, ReleaseError,
            sqlite3.Error, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Private publication rejected: {exc}") from exc


if __name__ == "__main__":
    main()
