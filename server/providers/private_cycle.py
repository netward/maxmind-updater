#!/usr/bin/env python3
"""Run a private evidence-to-publication cycle under one updater lock.

Strict candidate is the default. Auto may select a newly prepared independent
MaxMind baseline before activation, but never retries a failed activation.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time
import uuid

import yaml
import private_publication as pp
import rpki_lifecycle as rl
import rpki_pipeline as pipeline
import staged_publication as staged
import sync_providers as providers
from fetch_providers import ProviderUnavailable, TRANSIENT_CURL

STATE = "cycle-state.json"


def stamp():
    return datetime.now(timezone.utc).isoformat()


def load_config(base):
    config = yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Invalid configuration")
    return config


def state_path(root):
    path = root / STATE
    if path.exists() or path.is_symlink():
        st = path.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_mode & 0o077 or st.st_nlink != 1):
            raise ValueError("Unsafe cycle journal")
    return path


def check_previous(root):
    path = state_path(root)
    if not path.exists():
        return
    previous = providers.read_json(path)
    if (type(previous.get("schema_version")) is not int
            or previous["schema_version"] != 1
            or previous.get("status") not in ("running", "ok", "degraded", "failed", "interrupted")
            or type(previous.get("activation_started")) is not bool):
        raise ValueError("Invalid cycle journal")
    if (previous["status"] == "running"
            or previous["status"] in ("failed", "interrupted") and previous["activation_started"]):
        raise ValueError("Previous cycle requires inspection before retry")


def write_state(root, state):
    target = state_path(root)
    with tempfile.TemporaryDirectory(prefix=".cycle-state-", dir=root) as tmp:
        path = Path(tmp) / STATE
        providers.write_json(path, state)
        os.replace(path, target)
        providers.fsync_dir(root)


def provider_unavailable(exc):
    if isinstance(exc, ProviderUnavailable):
        return True
    if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
        cmd = exc.cmd
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "curl":
            return isinstance(exc, subprocess.TimeoutExpired) or exc.returncode in TRANSIENT_CURL
    return False


def run(base, root, timeout=1800, *, mode="candidate"):
    """Acquire one global lock; internal stages never reacquire it."""
    base, root = Path(base).resolve(), Path(root)
    if root.is_symlink() or base == root.resolve() or base in root.resolve().parents or root.resolve() in base.parents:
        raise ValueError("Use separate MaxMind and private roots")
    if type(timeout) is not int or not 60 <= timeout <= 3600:
        raise ValueError("Validation timeout must be 60..3600 seconds")
    if mode not in ("candidate", "auto"):
        raise ValueError("Invalid private cycle mode")
    with providers.updater_lock():
        root = pp.private_root(root)
        check_previous(root)
        state = {"schema_version": 1, "run_id": uuid.uuid4().hex,
                 "status": "running", "requested_mode": mode, "stage": "preflight",
                 "activation_started": False, "started_at": stamp(),
                 "stage_seconds": {}}
        write_state(root, state)

        def phase(name):
            state["stage"] = name
            write_state(root, state)

        def stage(name, action):
            phase(name)
            print(f"[cycle] {name} started", flush=True)
            now = time.monotonic()
            try:
                value = action()
            finally:
                state["stage_seconds"][name] = round(time.monotonic() - now, 3)
            print(f"[cycle] {name} completed in {state['stage_seconds'][name]:.3f}s", flush=True)
            write_state(root, state)
            return value

        try:
            config = load_config(base)
            staged.require_candidate(config)
            if config["candidate_build"].get("rpki_source") != "routinator_snapshot":
                raise ValueError("Private cycle requires routinator_snapshot")
            rl.assert_idle()
            archive = staged.archive_target(root)
            previous_archive = pp.sha256(archive) if archive.exists() else None
            original_inputs = staged.inputs(base, config)

            def check_inputs():
                if staged.json_digest(load_config(base)) != staged.json_digest(config):
                    raise ValueError("Cycle configuration changed")
                if staged.inputs(base, config) != original_inputs:
                    raise ValueError("Cycle inputs changed")

            generation = None
            prepare_mode = mode
            try:
                generation = stage("provider-sync", lambda: providers.refresh(root, config))
            except InterruptedError:
                raise
            except (ProviderUnavailable, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                if mode != "auto" or not provider_unavailable(exc):
                    raise
                # A failed transport cannot authorize stale provider evidence.
                # Prepare a fresh independent baseline, not the previous ZIP.
                state["fallback_reason"] = "provider_transport_unavailable"
                print("[cycle] Provider transport unavailable; preparing independent MaxMind", flush=True)
                prepare_mode = "maxmind"
            if generation is None and prepare_mode != "maxmind":
                raise ValueError("Provider sync did not commit a generation")
            state["provider_generation"] = generation.name if generation is not None else None
            check_inputs()
            rl.assert_idle()
            # Auto uses the existing bounded RPKI and pre-save preparation
            # fallback gates. No fallback is attempted after a save/commit failure.
            meta = stage("maxmind-prepare" if prepare_mode == "maxmind" else "rpki-and-prepare",
                         lambda: pipeline.prepare(base, root, config, prepare_mode, timeout))
            rl.assert_idle()
            phase("verify")
            check_inputs()
            actual = meta["prepared_mode"]
            allowed = ("candidate", "maxmind") if prepare_mode == "auto" else (prepare_mode,)
            if actual not in allowed or meta["inputs"] != original_inputs:
                raise ValueError("Cycle did not prepare the requested mode")
            if actual == "candidate":
                with providers.leased_evidence(root, config) as evidence:
                    current, manifest = providers.current_generation(providers.store(root))
                    if current != generation or evidence != generation or manifest != meta["generation"]:
                        raise ValueError("Cycle provider generation changed")
                state["rpki_generation"] = meta["rpki_snapshot"]["generation"]
            else:
                state.setdefault("fallback_reason", "candidate_prepare_unavailable")
                state["rpki_generation"] = None
            digest = pp.sha256(archive)
            if digest == previous_archive:
                raise ValueError("Cycle did not replace the prepared archive")
            with staged.open_archive(archive) as (_, saved):
                if saved != meta:
                    raise ValueError("Cycle prepared archive metadata differs")
            check_inputs()
            state.update(mode=actual, archive_sha256=digest, activation_started=True)
            # Once the journal records this boundary, any failure is ambiguous.
            # Strict activation of the chosen payload only; no second commit.
            selected = stage("activate", lambda: staged.activate(base, root, config, actual))
            if selected["sha256"] != meta["files"][staged.NAMES[actual]]["sha256"]:
                raise ValueError("Unexpected cycle active digest")
            rl.assert_idle()
            state.update(status="ok" if actual == "candidate" else "degraded",
                         stage="complete", active_sha256=selected["sha256"], finished_at=stamp())
            write_state(root, state)
            return state
        except Exception as exc:
            state.update(status="interrupted" if isinstance(exc, InterruptedError) else "failed",
                         error_type=type(exc).__name__, finished_at=stamp())
            try:
                write_state(root, state)
            except Exception:
                # The earlier durable running marker remains fail-closed.
                print("[cycle] Could not persist terminal state; inspect journal before retry", flush=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--mode", choices=("candidate", "auto"), default="candidate")
    parser.add_argument("--validation-timeout", type=int, default=1800)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Managed private cycle requires root")
    old = {sig: signal.signal(sig, rl.interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        result = run(args.base, args.root, args.validation_timeout, mode=args.mode)
        print(json.dumps(result, indent=2), flush=True)
    except InterruptedError:
        parser.exit(1, "Private cycle interrupted; inspect state before retrying\n")
    except Exception as exc:
        # Provider errors can contain credentials. Do not echo raw exceptions.
        parser.exit(1, f"Private cycle rejected ({type(exc).__name__}); inspect stage logs and state\n")
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    main()
