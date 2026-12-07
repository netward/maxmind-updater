#!/usr/bin/env python3
"""Check local Routinator status and protect accepted VRP counts from regressions."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import argparse
import fcntl
import json
import math
import os
import re
import stat
import subprocess
import tempfile

import yaml

TALS = ("afrinic", "apnic", "arin", "lacnic", "ripe")
KEYS = ("ipv4", "ipv6", *TALS)


def settings(config):
    value = config.get("rpki_health", {})
    if not isinstance(value, dict) or set(value) - {
            "enabled", "max_rejected_percent", "max_drop_percent"}:
        raise ValueError("Invalid rpki_health options")
    if type(value.get("enabled", False)) is not bool:
        raise ValueError("rpki_health.enabled must be boolean")
    result = {"enabled": value.get("enabled", False)}
    for key, default in (("max_rejected_percent", 5), ("max_drop_percent", 10)):
        n = value.get(key, default)
        if type(n) is not int or not 0 <= n <= 50:
            raise ValueError(f"Invalid rpki_health.{key}")
        result[key] = n
    return result


def obj(value):
    if not isinstance(value, dict):
        raise ValueError("Malformed Routinator JSON object")
    return value


def number(value):
    if type(value) is not int or value < 0:
        raise ValueError("Malformed Routinator counter")
    return value


def stamp(value):
    if not isinstance(value, str):
        raise ValueError("Missing Routinator timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Missing Routinator timezone")
    return parsed.astimezone(timezone.utc)


def fetch_status(directory, *, startup=False):
    path = directory / "status.json"
    cmd = ["curl", "--disable", "--noproxy", "*", "--proto", "=http",
           "--fail", "--silent", "--show-error", "--connect-timeout", "5",
           "--max-time", "30", "--max-filesize", str(16 * 1024**2)]
    if startup:
        # Keep the exact HTTP status separate from curl's exit code. The
        # lifecycle controller decides whether an error is retryable.
        cmd.extend(["--write-out", "%{http_code}"])
    cmd.extend(["--output", str(path), "http://127.0.0.1:8323/api/v1/status"])
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True} if startup else {}
    subprocess.run(cmd, check=True, timeout=40, env={"PATH": os.defpath}, **kwargs)
    if not 0 < path.stat().st_size <= 16 * 1024**2:
        raise ValueError("Invalid Routinator status size")
    return obj(json.loads(path.read_text(encoding="utf-8")))


def counts(value):
    value = obj(value)
    if set(value) != set(KEYS):
        raise ValueError("Incomplete RPKI count history")
    result = {k: number(value[k]) for k in KEYS}
    if not all(result.values()):
        raise ValueError("Empty RPKI count history")
    return result


def previous_counts(root):
    path = root / "rpki-health.json"
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 65536:
        raise ValueError("Unsafe RPKI health history")
    state = obj(json.loads(path.read_text(encoding="utf-8")))
    if state.get("schema_version") != 1:
        raise ValueError("Unknown RPKI health history schema")
    return counts(state["counts"])


def check_status(raw, options, max_age_hours, previous=None, now=None):
    now = now or datetime.now(timezone.utc)
    raw = obj(raw)
    clock = stamp(raw["now"])
    start, done = stamp(raw["lastUpdateStart"]), stamp(raw["lastUpdateDone"])
    if abs(now - clock) > timedelta(minutes=2):
        raise ValueError("Routinator clock differs from local time")
    if start > now or done > now:
        raise ValueError("Routinator validation timestamp in future")
    updating = start > done
    if now - done > timedelta(hours=max_age_hours):
        raise ValueError("Routinator completed validation is stale")
    if updating:
        # lastUpdateStart refers to the running cycle. The duration and
        # lastUpdateDone describe the previous completed cycle.
        duration = raw.get("lastUpdateDuration")
        if (type(duration) not in (int, float) or not 0 <= duration <= max_age_hours * 3600
                or not math.isfinite(duration)):
            raise ValueError("Routinator completed validation duration unavailable or invalid")
        # Duration may be truncated to seconds. Use a conservative lower bound.
        completed_start = done - timedelta(seconds=duration + 1)
    else:
        completed_start = start
    if now - completed_start > timedelta(hours=max_age_hours):
        raise ValueError("Routinator completed validation is stale")
    version = raw["version"]
    if not isinstance(version, str) or not version.startswith("routinator/"):
        raise ValueError("Unexpected validator version")
    payload = obj(raw["payload"])
    values = {f"ipv{f}": number(obj(payload[f"routeOriginsIPv{f}"])["final"]) for f in (4, 6)}
    anchors = obj(raw["tals"])
    details = {}
    for tal in TALS:
        if tal not in anchors:
            raise ValueError(f"Missing Routinator TAL: {tal}")
        record = obj(anchors[tal])
        valid = number(record["validPublicationPoints"])
        rejected = number(record["rejectedPublicationPoints"])
        values[tal] = number(record["vrpsFinal"])
        if not valid or not values[tal]:
            raise ValueError(f"Empty Routinator TAL: {tal}")
        if rejected * 100 > (valid + rejected) * options["max_rejected_percent"]:
            raise ValueError(f"Excess rejected publication points: {tal}")
        details[tal] = {"vrps": values[tal], "valid_points": valid, "rejected_points": rejected}
    values = counts(values)
    if previous is not None:
        previous = counts(previous)
        for key in KEYS:
            if (previous[key] - values[key]) * 100 > previous[key] * options["max_drop_percent"]:
                raise ValueError(f"RPKI count regression: {key}: {previous[key]} -> {values[key]}")
    return {"version": version, "serial": number(raw["serial"]),
            "validation_start": completed_start.isoformat(), "validation_done": done.isoformat(),
            "validation_state": "updating" if updating else "completed",
            "current_update_start": start.isoformat(),
            "counts": values, "tals": details, "bootstrap": previous is None}


def same_completed_validation(before, after):
    # A new cycle START alone does not change the completed payload.
    # A new completion, serial, count or TAL change is still rejected.
    return all(before[field] == after[field] for field in
               ("version", "serial", "validation_done", "counts", "tals"))


def check_export(before, after, vrps):
    if not same_completed_validation(before, after):
        raise ValueError("Routinator validation changed during VRP download; retry")
    start = max(int(stamp(state["validation_start"]).timestamp()) for state in (before, after))
    done = int(stamp(after["validation_done"]).timestamp())
    if not start <= vrps.generated <= done:
        raise ValueError("VRP export timestamp differs from completed validation")
    if vrps.row_counts != {4: after["counts"]["ipv4"], 6: after["counts"]["ipv6"]}:
        raise ValueError("VRP export counts differ from Routinator status")


def save_accepted(root, status, digest):
    # Persist only after the export passes validation. A failed state write
    # fails the caller; the previous count history remains conservative.
    path = root / "rpki-health.json"
    previous_counts(root)
    with tempfile.TemporaryDirectory(prefix=".rpki-health-", dir=root) as tmp:
        stage = Path(tmp) / "health.json"
        with stage.open("x", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(dict(status, schema_version=1, vrp_sha256=digest), handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, path)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/root/mmu-private-candidates"))
    parser.add_argument("--config", type=Path, default=Path("/opt/maxmind-updater/config.yaml"))
    parser.add_argument("--refresh", action="store_true",
                        help="Also validate export and persist accepted count history")
    args = parser.parse_args()
    try:
        from private_publication import private_root
        from rpki_guard import refresh_local
        config = yaml.safe_load(args.config.read_text())
        options = settings(config)
        age = config.get("candidate_build", {}).get("rpki_max_age_hours", 24)
        if type(age) is not int or not 1 <= age <= 48:
            raise ValueError("Invalid rpki_max_age_hours")
        if not options["enabled"]:
            raise ValueError("Explicitly enable rpki_health first")
        with Path("/run/lock/maxmind-updater.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            root = private_root(args.root)
            if args.refresh:
                refresh_local(root, age, health=options)
                print((root / "rpki-health.json").read_text())
            else:
                with tempfile.TemporaryDirectory(prefix=".status-", dir=root) as tmp:
                    print(json.dumps(check_status(fetch_status(Path(tmp)), options, age,
                                                  previous_counts(root)), indent=2))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Routinator health rejected: {exc}") from exc


if __name__ == "__main__":
    main()
