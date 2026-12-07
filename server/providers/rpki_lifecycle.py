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
import sys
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
    "CapabilityBoundingSet=", "Nice=0", "CPUWeight=100", "IOWeight=100",
    "MemoryAccounting=yes", "IOAccounting=yes",
)


def command(*args, check=True, timeout=40):
    return subprocess.run(args, check=check, timeout=timeout, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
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
                "allow-dubious-hosts": False, "exceptions": [],
                "disable-rrdp": False, "disable-rsync": False}
    for key, value in expected.items():
        if cfg.get(key) != value:
            raise ValueError(f"Managed Routinator requires {key} as configured on the test host")


def assert_owned(unit):
    if state(DAEMON) != "inactive" or state(unit) != "active":
        raise ValueError("Managed Routinator session is not the only active validator")
    pid = int(command("systemctl", "show", unit, "-p", "MainPID", "--value").stdout)
    if not pid or validator_pids() != {pid}:
        raise ValueError("Unexpected Routinator process ownership")


def progress(message):
    print(f"[RPKI] {message}", file=sys.stderr, flush=True)


USAGE_FIELDS = ("MemoryCurrent", "MemoryPeak", "MemorySwapCurrent",
                "MemorySwapPeak", "CPUUsageNSec", "IOReadBytes", "IOWriteBytes")


def report_usage(unit):
    """Best-effort telemetry before --collect removes the transient unit."""
    try:
        result = command("systemctl", "show", unit,
                         *("-p" + key for key in USAGE_FIELDS), timeout=5)
        values = {}
        for line in result.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep and key in USAGE_FIELDS and value.isascii() and value.isdecimal():
                number = int(value)
                if number < 2**64 - 1:
                    values[key] = number
        progress("Transient unit resource counters: " + json.dumps(values, sort_keys=True))
    except InterruptedError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        progress("Transient unit resource counters unavailable: " + type(exc).__name__)


def retryable_status(exc):
    # 503: initial validation has not produced a payload.
    # 7, 28, 52, 56: connection/startup/receive failures.
    if exc.returncode == 22:
        return (exc.stdout or "").strip() == "503"
    return exc.returncode in (7, 28, 52, 56)


def wait_completed(stage, unit, started, timeout):
    begin = time.monotonic()
    deadline = begin + timeout
    next_log = begin
    next_usage = begin + 300
    last_reason = None
    polls = 0
    unavailable = 0
    progress(f"Waiting for network-backed validation; timeout={timeout}s")
    while time.monotonic() < deadline:
        assert_owned(unit)
        reason = "waiting for a fresh completed cycle"
        polls += 1
        try:
            raw = rh.fetch_status(stage, startup=True)
        except subprocess.CalledProcessError as exc:
            if not retryable_status(exc):
                raise ValueError(f"Routinator status request failed: curl={exc.returncode}, "
                                 f"HTTP={exc.stdout or 'unknown'}, {exc.stderr or ''}") from exc
            unavailable += 1
            reason = "initial validation in progress (HTTP 503 expected)" if exc.returncode == 22 else f"API not ready (curl={exc.returncode})"
        else:
            if raw.get("lastUpdateStart") and raw.get("lastUpdateDone"):
                done = rh.stamp(raw["lastUpdateDone"])
                if done >= started:
                    if rs.network_cycle(raw):
                        progress(f"Validation completed; elapsed={int(time.monotonic()-begin)}s; "
                                 f"polls={polls}, unavailable={unavailable}")
                        return
                    reason = "cached initial validation complete; waiting for network-backed cycle"
        now = time.monotonic()
        if now >= next_log or reason != last_reason:
            progress(f"{reason}; elapsed={int(now-begin)}s, remaining={max(0, int(deadline-now))}s; "
                     f"polls={polls}, unavailable={unavailable}")
            next_log = now + 120
            last_reason = reason
        if now >= next_usage:
            report_usage(unit)
            next_usage = now + 300
        interval = 2 if now-begin < 30 else 10
        time.sleep(min(interval, max(0, deadline - now)))
    report_usage(unit)
    raise ValueError(f"Timed out waiting for a network-backed Routinator validation "
                     f"after {timeout}s; polls={polls}, unavailable={unavailable}; unit={unit}")


@contextmanager
def defer_interrupts():
    # Keep launch and cleanup systemctl transactions intact on Ctrl+C/SIGTERM.
    # A pending signal is delivered when the previous mask is restored.
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


@contextmanager
def managed_session(stage, timeout=1800, *, validation_threads=None):
    if type(timeout) is not int or not 60 <= timeout <= 3600:
        raise ValueError("Validation timeout must be 60..3600 seconds")
    if validation_threads is not None and (type(validation_threads) is not int or validation_threads not in (1, 2)):
        raise ValueError("Experimental validation thread override must be 1 or 2")
    check_config()
    assert_idle()
    unit = "mmu-routinator-session-" + uuid.uuid4().hex + ".service"
    started = datetime.now(timezone.utc)
    args = ["systemd-run", "--quiet", "--collect", "--unit=" + unit,
            "--service-type=exec", "--property=RuntimeMaxSec=" + str(timeout + 300) + "s"]
    args.extend("--property=" + p for p in HARDENING)
    args.extend(["/usr/bin/routinator", "--config=" + str(CONFIG), "--syslog"])
    if validation_threads is not None:
        args.append("--validation-threads=" + str(validation_threads))
        progress(f"Experimental validation thread override: {validation_threads}")
    args.append("server")
    print(f"Starting managed Routinator: {unit}", flush=True)
    try:
        with defer_interrupts():
            command(*args)
        wait_completed(stage, unit, started, timeout)
        progress("Downloading coherent status and VRP export")
        yield started
        assert_owned(unit)
        report_usage(unit)
    finally:
        # A unique unit name avoids stopping any pre-existing instance. Even
        # on ambiguous start failure, only our own transient unit is targeted.
        with defer_interrupts():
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
    parser.add_argument("--validation-threads", type=int, choices=(1, 2),
                        help="Override threads for this transient capture only")
    args = parser.parse_args()
    old = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        if os.geteuid() != 0:
            raise ValueError("Managed refresh requires root for transient systemd service")
        config = yaml.safe_load(args.config.read_text())
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            progress("Checking previous snapshot and count history")
            result = rs.capture(args.root, config,
                                session=lambda stage: managed_session(stage, args.validation_timeout,
                                                                      validation_threads=args.validation_threads))
        progress("Snapshot committed")
        print(json.dumps(result, indent=2))
    except InterruptedError as exc:
        raise SystemExit(f"Managed RPKI refresh interrupted: {exc}; inspect current generation") from exc
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"Managed RPKI refresh rejected: {exc}; {exc.stderr or ''}") from exc
    except rs.ERRORS as exc:
        raise SystemExit(f"Managed RPKI refresh rejected: {exc}") from exc
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    main()
