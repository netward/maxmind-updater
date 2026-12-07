#!/usr/bin/env python3
"""Explicitly managed, short-lived Routinator session for private snapshots."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import argparse
import fcntl
import json
import os
import signal
import socket
import subprocess
import time
import uuid

import yaml
import routinator_health as rh
import rpki_snapshot as rs
from private_publication import LOCK

CONFIG = Path("/etc/routinator/routinator.conf")
DAEMON = "routinator.service"
# Match the packaged unit shown on the test host. No permanent unit changes.
HARDENING = (
    "User=routinator", "Restart=no", "KillMode=control-group", "TimeoutStopSec=30s",
    "LockPersonality=yes", "MemoryDenyWriteExecute=yes", "NoNewPrivileges=yes",
    "PrivateDevices=yes", "PrivateTmp=yes", "ProtectControlGroups=yes",
    "ProtectHome=yes", "ProtectKernelModules=yes", "ProtectKernelTunables=yes",
    "ProtectSystem=strict", "ReadWritePaths=/var/lib/routinator/",
    "RemoveIPC=yes", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
    "RestrictNamespaces=yes", "RestrictRealtime=yes", "RestrictSUIDSGID=yes",
    "StateDirectory=routinator", "SystemCallArchitectures=native",
    "SystemCallErrorNumber=EPERM", "SystemCallFilter=@system-service",
    "CapabilityBoundingSet=", "Nice=5", "CPUWeight=50", "IOWeight=50",
)


def command(*args, check=True, timeout=40):
    return subprocess.run(args, check=check, timeout=timeout, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={"PATH": os.defpath, "LC_ALL": "C"})


def state(unit):
    result = command("systemctl", "show", unit, "-p", "ActiveState", "--value")
    return result.stdout.strip()


def validator_pids():
    result = command("pgrep", "-x", "routinator", check=False)
    if result.returncode == 1:
        return set()
    result.check_returncode()
    return {int(p) for p in result.stdout.split()}


def port_open():
    try:
        with socket.create_connection(("127.0.0.1", 8323), timeout=1):
            return True
    except ConnectionRefusedError:
        return False


def assert_idle():
    if state(DAEMON) != "inactive" or validator_pids() or port_open():
        raise ValueError("Routinator already running or port 8323 in use; stop it explicitly before managed refresh")


def check_config():
    # A managed session must not expose an RTR or other HTTP listener, use
    # a different cache, or silently relax the validated policy.
    import tomllib
    with CONFIG.open("rb") as handle:
        cfg = tomllib.load(handle)
    expected = {"repository-dir": "/var/lib/routinator/rpki-cache",
                "http-listen": ["127.0.0.1:8323"], "http-tls-listen": [],
                "rtr-listen": [], "rtr-tls-listen": [],
                "strict": True, "stale": "reject", "unsafe-vrps": "reject",
                "allow-dubious-hosts": False, "exceptions": []}
    for key, value in expected.items():
        if cfg.get(key) != value:
            raise ValueError(f"Managed Routinator requires {key} as configured on the test host")


def assert_owned(unit):
    if state(DAEMON) != "inactive" or state(unit) != "active":
        raise ValueError("Managed Routinator session is not the only active validator")
    pid = int(command("systemctl", "show", unit, "-p", "MainPID", "--value").stdout)
    if not pid or validator_pids() != {pid}:
        raise ValueError("Unexpected Routinator process ownership")


def wait_completed(stage, unit, started, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        assert_owned(unit)
        try:
            raw = rh.fetch_status(stage)
        except subprocess.CalledProcessError:
            # API can be unavailable while the initial validation starts.
            time.sleep(2)
            continue
        if raw.get("lastUpdateStart") and raw.get("lastUpdateDone"):
            start = rh.stamp(raw["lastUpdateStart"])
            done = rh.stamp(raw["lastUpdateDone"])
            if started <= start <= done:
                return
        time.sleep(2)
    raise ValueError("Timed out waiting for a new completed Routinator validation")


@contextmanager
def managed_session(stage, timeout=1800):
    if type(timeout) is not int or not 60 <= timeout <= 3600:
        raise ValueError("Validation timeout must be 60..3600 seconds")
    check_config()
    assert_idle()
    unit = "mmu-routinator-session-" + uuid.uuid4().hex + ".service"
    started = datetime.now(timezone.utc)
    args = ["systemd-run", "--quiet", "--collect", "--unit=" + unit,
            "--service-type=exec", "--property=RuntimeMaxSec=" + str(timeout + 300) + "s"]
    args.extend("--property=" + p for p in HARDENING)
    args.extend(["/usr/bin/routinator", "--config=" + str(CONFIG), "--syslog", "server"])
    print(f"Starting managed Routinator: {unit}", flush=True)
    try:
        command(*args)
        wait_completed(stage, unit, started, timeout)
        yield started
        assert_owned(unit)
    finally:
        # A unique unit name avoids stopping any pre-existing instance. Even
        # on ambiguous start failure, only our own transient unit is targeted.
        stopped = command("systemctl", "stop", unit, check=False, timeout=70)
        if stopped.returncode and state(unit) not in ("inactive", "failed"):
            raise ValueError("Could not stop managed Routinator")
        assert_idle()
        print(f"Managed Routinator stopped: {unit}", flush=True)


def interrupt(signum, frame):
    raise InterruptedError(f"Managed refresh interrupted by signal {signum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--validation-timeout", type=int, default=1800)
    args = parser.parse_args()
    old = signal.signal(signal.SIGTERM, interrupt)
    try:
        if os.geteuid() != 0:
            raise ValueError("Managed refresh requires root for transient systemd service")
        config = yaml.safe_load(args.config.read_text())
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = rs.capture(args.root, config,
                                session=lambda stage: managed_session(stage, args.validation_timeout))
        print(json.dumps(result, indent=2))
    except rs.ERRORS as exc:
        raise SystemExit(f"Managed RPKI refresh rejected: {exc}") from exc
    finally:
        signal.signal(signal.SIGTERM, old)


if __name__ == "__main__":
    main()
