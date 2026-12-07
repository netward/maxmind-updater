#!/usr/bin/env python3
"""Manually run a strict private evidence-to-publication cycle under one lock.

No public publication, timer changes, or automatic fallback. A failed stage
never advances to the next stage. A commit failure requires inspection.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import time

import yaml
import private_publication as pp
import rpki_lifecycle as rl
import rpki_pipeline as pipeline
import staged_publication as staged
import sync_providers as providers


def load_config(base):
    config = yaml.safe_load((base / "config.yaml").read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Invalid configuration")
    return config


def run(base, root, timeout=1800):
    """Acquire one global lock; internal stages never reacquire it."""
    base, root = Path(base).resolve(), Path(root)
    if root.is_symlink() or base == root.resolve() or base in root.resolve().parents or root.resolve() in base.parents:
        raise ValueError("Use separate MaxMind and private roots")
    if type(timeout) is not int or not 60 <= timeout <= 3600:
        raise ValueError("Validation timeout must be 60..3600 seconds")
    with providers.updater_lock():
        config = load_config(base)
        staged.require_candidate(config)
        if config["candidate_build"].get("rpki_source") != "routinator_snapshot":
            raise ValueError("Private cycle requires routinator_snapshot")
        rl.assert_idle()
        root = pp.private_root(root)
        archive = staged.archive_target(root)
        previous_archive = pp.sha256(archive) if archive.exists() else None
        original_inputs = staged.inputs(base, config)
        started = datetime.now(timezone.utc).isoformat()
        timings = {}

        def check_inputs():
            if staged.json_digest(load_config(base)) != staged.json_digest(config):
                raise ValueError("Cycle configuration changed")
            if staged.inputs(base, config) != original_inputs:
                raise ValueError("Cycle inputs changed")

        def stage(name, action):
            print(f"[cycle] {name} started", flush=True)
            now = time.monotonic()
            value = action()
            timings[name] = round(time.monotonic() - now, 3)
            print(f"[cycle] {name} completed in {timings[name]:.3f}s", flush=True)
            return value

        generation = stage("provider-sync", lambda: providers.refresh(root, config))
        if generation is None:
            raise ValueError("Provider sync did not commit a generation")
        check_inputs()
        rl.assert_idle()
        # This strict call owns the transient validator lifecycle and prepares
        # only after the validator has exited and the snapshot is verified.
        meta = stage("rpki-and-prepare",
                     lambda: pipeline.prepare(base, root, config, "candidate", timeout))
        rl.assert_idle()
        check_inputs()
        if meta["prepared_mode"] != "candidate" or meta["inputs"] != original_inputs:
            raise ValueError("Cycle did not prepare a strict candidate")
        with providers.leased_evidence(root, config) as evidence:
            current, manifest = providers.current_generation(providers.store(root))
            if current != generation or evidence != generation or manifest != meta["generation"]:
                raise ValueError("Cycle provider generation changed")
        digest = pp.sha256(archive)
        if digest == previous_archive:
            raise ValueError("Cycle did not replace the prepared archive")
        with staged.open_archive(archive) as (_, saved):
            if saved != meta:
                raise ValueError("Cycle prepared archive metadata differs")
        check_inputs()
        selected = stage("activate", lambda: staged.activate(base, root, config, "candidate"))
        if selected["sha256"] != meta["files"][staged.NAMES["candidate"]]["sha256"]:
            raise ValueError("Unexpected cycle active digest")
        rl.assert_idle()
        return {"status": "ok", "mode": "candidate", "started_at": started,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "provider_generation": generation.name,
                "rpki_generation": meta["rpki_snapshot"]["generation"],
                "archive_sha256": digest, "active_sha256": selected["sha256"],
                "stage_seconds": timings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--validation-timeout", type=int, default=1800)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Managed private cycle requires root")
    old = {sig: signal.signal(sig, rl.interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        result = run(args.base, args.root, args.validation_timeout)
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
