#!/usr/bin/env python3
"""Stage a reviewed candidate overlay against an exact baseline, never publish."""
from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from build_candidate import read_dat, difference, union, count, validate_diff, address
from geobase_release import sha256
from fetch_providers import private_dir, parse_json
from import_evidence import HEX

SOURCES = {"ipinfo": "ipinfo-lite", **{
    f"{source}-v{family}": source for source in ("caida-pfx2as", "ripe-ris") for family in (4, 6)}}
POLICY = "missing-maxmind-asn-dual-bgp-private"
DAT_LIMIT = 512 * 1024**2
REPORT_LIMIT = 8 * 1024**2


def copy_input(source, dest, limit):
    """Snapshot regular inputs; validate the copied bytes, not a mutable path."""
    st = source.lstat()
    if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= limit:
        raise ValueError(f"Unsafe or oversized input: {source.name}")
    with source.open("rb") as src, dest.open("xb") as out:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("Nonregular input")
        remaining = limit
        while chunk := src.read(1024 * 1024):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Input grew beyond size limit")
            out.write(chunk)
    dest.chmod(0o600)
    return sha256(dest)


def check_sources(report, allow_unverified):
    if type(report.get("schema_version")) is not int or report["schema_version"] != 1 or report.get("policy") != POLICY:
        raise ValueError("Unexpected candidate report schema or policy")
    sources = report.get("sources")
    if not isinstance(sources, dict) or set(sources) != set(SOURCES):
        raise ValueError("Missing or unexpected candidate sources")
    for key, source in SOURCES.items():
        meta = sources[key]
        if (not isinstance(meta, dict) or meta.get("source") != source
                or not isinstance(meta.get("input_sha256"), str)
                or not HEX.fullmatch(meta["input_sha256"])
                or type(meta.get("checksum_matched")) is not bool):
            raise ValueError(f"Invalid source metadata: {key}")
        if not meta["checksum_matched"] and (key == "ipinfo" or not allow_unverified):
            raise ValueError(f"Source lacks verified checksum: {key}")
    groups = report.get("groups")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("Missing configured groups")
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", t) or re.fullmatch(r"[a-z]{2}", t)
           or t == "private" for t in groups):
        raise ValueError("Unsafe or reserved candidate tag")
    return set(groups)


def verify_bundle(report, old, new, groups):
    if old.keys() != new.keys() or not groups.issubset(old):
        raise ValueError("Candidate tags differ from baseline")
    expected = {t: old[t] for t in groups}
    approved = {t: {f: difference(new[t][f], old[t][f]) for f in (4, 6)} for t in groups}
    measured = validate_diff(old, new, expected, approved)
    if measured != report.get("coverage"):
        raise ValueError("Candidate coverage differs from report")
    selection = report.get("selection")
    if not isinstance(selection, dict) or set(selection) != {"4", "6"}:
        raise ValueError("Invalid selection report")
    for f in (4, 6):
        if set(selection[str(f)]) != groups:
            raise ValueError("Selection groups differ from configured groups")
        for t in groups:
            stats = selection[str(f)][t]
            values = [stats[k] for k in ("eligible", "caida-pfx2as", "ripe-ris")]
            if any(not isinstance(v, str) or not re.fullmatch(r"0|[1-9][0-9]{0,38}", v) for v in values):
                raise ValueError("Invalid selection counters")
            eligible, caida, ris = map(int, values)
            if not 0 <= ris <= caida <= eligible <= 2**(32 if f == 4 else 128):
                raise ValueError("Invalid BGP selection counters")
            if ris != count(approved[t][f]):
                raise ValueError("BGP selection and DAT additions differ")
    return approved


def select_overlays(old, approved, groups, allowed, max_growth_bps):
    if not allowed or not allowed.issubset(groups):
        raise ValueError("Explicit allowlist must contain configured group tags")
    if type(max_growth_bps) is not int or not 1 <= max_growth_bps <= 100:
        raise ValueError("Growth limit must be 1..100 basis points")
    selected = {t: approved[t] for t in allowed}
    for t, families in selected.items():
        for f, additions in families.items():
            n = count(additions)
            if n * 10000 > count(old[t][f]) * max_growth_bps:
                raise ValueError(f"Growth cap exceeded: {t} IPv{f}")
            if not n:
                continue
            # Existing group overlaps are retained; NEW overlaps are prohibited.
            other = union(r for tag in groups - {t} for r in
                          old[tag][f] + selected.get(tag, {}).get(f, []))
            if count(difference(additions, other)) != n:
                raise ValueError(f"New group overlap: {t} IPv{f}")
    if not any(r for families in selected.values() for r in families.values()):
        raise ValueError("No approved additions for selected tags")
    return selected


def compile_overlay(stage, baseline, selected, builder):
    text = stage / "overlay"
    text.mkdir(mode=0o700)
    for tag, families in sorted(selected.items()):
        cidrs = [str(n) for f, ranges in sorted(families.items()) for a, b in ranges
                 for n in ipaddress.summarize_address_range(address(f, a), address(f, b))]
        if cidrs:
            (text / f"{tag}.txt").write_text("\n".join(cidrs) + "\n", encoding="utf-8")
    config = stage / "builder.json"
    output = stage / "geoip-staged.dat"
    config.write_text(json.dumps({
        "input": [{"type": "v2rayGeoIPDat", "action": "add", "args": {"uri": str(baseline)}},
                  {"type": "text", "action": "add", "args": {"inputDir": str(text)}}],
        "output": [{"type": "v2rayGeoIPDat", "action": "output",
                    "args": {"outputDir": str(stage), "outputName": output.name}}]
    }), encoding="utf-8")
    subprocess.run([str(builder), "-c", str(config)], cwd=stage, check=True, timeout=600)
    return output


def run(bundle, baseline, root, builder, expected_report, allowed, max_growth_bps=10,
        allow_unverified=False):
    if not HEX.fullmatch(expected_report):
        raise ValueError("Require exact lowercase SHA256 of reviewed report")
    root, builder = root.resolve(), builder.resolve()
    for forbidden in (Path("/opt/maxmind-updater"), Path("/var/www"), Path("/usr/share/nginx")):
        if root == forbidden or forbidden in root.parents:
            raise ValueError("Use a separate private staging root")
    if not bundle.is_dir():
        raise ValueError("Missing candidate bundle")
    private_dir(bundle)
    root = private_dir(root)
    if not builder.is_file() or not os.access(builder, os.X_OK):
        raise ValueError("Missing executable GeoIP builder")
    if shutil.disk_usage(root).free < 2 * 1024**3:
        raise ValueError("Require at least 2 GiB free for staging")
    final = root / "staged"
    fd = os.open(root / ".stage.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if final.exists() or final.is_symlink():
            raise ValueError("Staged bundle already exists")
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as tmp:
            stage = Path(tmp)
            report_path = stage / "candidate-report.json"
            if copy_input(bundle / report_path.name, report_path, REPORT_LIMIT) != expected_report:
                raise ValueError("Reviewed report SHA256 mismatch")
            report = parse_json(report_path)
            groups = check_sources(report, allow_unverified)
            builder_hash = sha256(builder)
            if builder_hash != report.get("builder_sha256"):
                raise ValueError("Converter differs from reviewed candidate build")
            ref, trial, actual = (stage / n for n in ("reference.dat", "trial.dat", "baseline.dat"))
            for name, dest, key in (
                    ("geoip-baseline.dat", ref, "baseline_sha256"),
                    ("geoip-candidate.dat", trial, "candidate_sha256")):
                if copy_input(bundle / name, dest, DAT_LIMIT) != report.get(key):
                    raise ValueError(f"Bundle hash mismatch: {name}")
            actual_hash = copy_input(baseline, actual, DAT_LIMIT)
            print("Verifying reviewed DAT coverage and baseline", flush=True)
            old, new = read_dat(ref), read_dat(trial)
            approved = verify_bundle(report, old, new, groups)
            if read_dat(actual) != old:
                raise ValueError("Supplied baseline coverage differs; rebuild candidate from matching snapshot")
            selected = select_overlays(old, approved, groups, allowed, max_growth_bps)
            print("Compiling explicitly allowed overlay", flush=True)
            output = compile_overlay(stage, actual, selected, builder)
            if sha256(builder) != builder_hash:
                raise ValueError("Converter changed during staging")
            print("Validating exact staged DAT coverage", flush=True)
            diff = validate_diff(old, read_dat(output), {t: old[t] for t in groups}, selected)
            result = stage / "result"
            result.mkdir(mode=0o700)
            target = result / output.name
            os.replace(output, target)
            target.chmod(0o600)
            metadata = {"schema_version": 1, "policy": "reviewed-overlay-private",
                        "candidate_report_sha256": expected_report,
                        "input_baseline_sha256": actual_hash,
                        "reviewed_candidate_sha256": report["candidate_sha256"],
                        "builder_sha256": builder_hash, "staged_sha256": sha256(target),
                        "allowed_groups": sorted(allowed), "max_growth_bps": max_growth_bps,
                        "allow_unverified_bgp": allow_unverified, "sources": report["sources"],
                        "coverage": diff}
            manifest = result / "stage-report.json"
            manifest.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
            manifest.chmod(0o600)
            os.rename(result, final)
    print(f"Private staged DAT ready: {final}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "baseline", "root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--builder", type=Path, default=Path("/usr/local/bin/geoip"))
    parser.add_argument("--expected-report-sha256", required=True)
    parser.add_argument("--allow-tag", action="append", required=True)
    parser.add_argument("--max-growth-bps", type=int, default=10)
    parser.add_argument("--allow-unverified-bgp", action="store_true")
    args = parser.parse_args()
    try:
        run(args.bundle, args.baseline, args.root, args.builder,
            args.expected_report_sha256, set(args.allow_tag), args.max_growth_bps,
            args.allow_unverified_bgp)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Staging rejected: {exc}") from exc


if __name__ == "__main__":
    main()
