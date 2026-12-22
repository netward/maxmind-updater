#!/usr/bin/env python3
"""Explicitly reproject the enrolled, hot MaxMind pin to an existing HTTP export.

Only an already committed GeoIP may change. The caller reviews a selection
under the publication lock and supplies its digest to a separate apply.
"""
import argparse
from contextlib import contextmanager, redirect_stdout
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic_ns

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publication_writer as writer
import publication_export as delivery
from geobase_release import dat_verification_scope
from split_publication_locks import LockTimeout, StalePreparation

BUDGET_NS = 30_000_000_000


@contextmanager
def _locked(config, destination, expected_sha256, timeout):
    if (type(timeout) not in (int, float) or not 0 <= timeout <= 30
            or not math.isfinite(timeout)):
        raise ValueError("Lock timeout must be between 0 and 30 seconds")
    locks = writer.Coordinator(config, destination, expected_sha256)
    # No legacy data, builder or preparation workspace is consumed. Other
    # writers compare their captured epoch under this same lock before commit.
    with locks.lock("publication", timeout=timeout) as wait, dat_verification_scope():
        if timeout and wait > timeout:
            raise LockTimeout("Publication lock acquired too late")
        yield locks, wait


def _state(locks):
    locks.require("publication")
    locks.verify()
    writer._idle(locks)
    root = locks.base / "geobase"
    state = locks.state()
    if state["geoip"]["geoip.dat"] != state["pin"]["sha256"]:
        raise ValueError("Private GeoIP differs from the enrolled MaxMind pin")
    writer.life.handoff.verify_pin(locks.config, root, locks.store, state["pin"])
    writer.r.module.coherent(locks, root)
    return state


def _selection(locks, export):
    root = locks.base / "geobase"
    writer._validate_layout(locks.original, locks.base, export)
    previous = delivery.preflight(root, export)
    if previous is None:
        raise ValueError("Emergency switch requires an existing verified export")
    state = _state(locks)
    target = state["pin"]["sha256"]
    module = state["module"]["module.txt"]
    meta = delivery._source(root, {"geoip": target, "module": module})
    # Equal module bytes alone do not preserve its HTTP manifest timestamp.
    if (previous["module_sha256"] != module or
            (Path(previous["current"]) / "module-latest.json").read_bytes()
            != meta["module-latest.json"]):
        raise ValueError("Emergency switch would change the published module")
    snapshot = delivery._snapshot_id(meta)
    changed = previous["geoip_sha256"] != target
    if changed != (previous["snapshot"] != snapshot):
        raise ValueError("Refusing a metadata-only GeoIP switch")
    proposal = {
        "schema_version": 1, "scope": "maxmind-hot-pin-export",
        "destination": str(locks.base), "plan_sha256": locks.expected,
        "export": str(export), "export_identity": delivery._directory(export, 0o711),
        "generation": state["generation"], "state_sha256": writer.migration.plan_sha256(state),
        "from_snapshot": previous["snapshot"], "target_snapshot": snapshot,
        "from_geoip_sha256": previous["geoip_sha256"], "target_geoip_sha256": target,
        "module_sha256": module, "changed": changed, "promotion_authorized": False,
    }
    proposal["selection_sha256"] = writer.migration.plan_sha256(proposal)
    return proposal, state


def plan(config, destination, expected_sha256, *, export, timeout=5):
    """No mutation or fence. A stale selection never authorizes a later epoch."""
    with _locked(config, destination, expected_sha256, timeout) as (locks, _):
        return _selection(locks, Path(export))[0]


def apply(config, destination, expected_sha256, *, export, selection_sha256,
          timeout=5, checkpoint=lambda _: None):
    """Measure from API entry through verified publication and lock release."""
    start = monotonic_ns()
    if not isinstance(selection_sha256, str) or not writer.rb.DIGEST.fullmatch(selection_sha256):
        raise ValueError("Expected reviewed selection SHA256")
    export = Path(export)
    with _locked(config, destination, expected_sha256, timeout) as (locks, wait):
        selected, state = _selection(locks, export)
        if selected["selection_sha256"] != selection_sha256:
            raise StalePreparation("Emergency selection changed, review a new plan")
        root = locks.base / "geobase"
        generation = locks.fence()
        expected = dict(state, generation=state["generation"] + 1)

        def guard(point):
            checkpoint(point)
            if point in ("emergency-fenced", "export-before-switch"):
                current = delivery.preflight(root, export)
                if (_state(locks) != expected or current is None or
                        delivery._directory(export, 0o711) != selected["export_identity"] or
                        current["snapshot"] != selected["from_snapshot"]):
                    raise StalePreparation("Emergency source or export changed")

        guard("emergency-fenced")
        with writer.authorized(locks, root, generation):
            projection = delivery.publish(root, export, selected["target_geoip_sha256"],
                                          selected["module_sha256"], config=config, checkpoint=guard)
        after = delivery.preflight(root, export)
        if (_state(locks) != expected or after is None
                or delivery._directory(export, 0o711) != selected["export_identity"]
                or after["snapshot"] != selected["target_snapshot"]
                or after["geoip_sha256"] != selected["target_geoip_sha256"]
                or after["module_sha256"] != selected["module_sha256"]
                or projection != dict(after, changed=selected["changed"])):
            raise ValueError("Emergency postcheck failed, inspect the live pointer")
    elapsed = monotonic_ns() - start
    within = elapsed <= BUDGET_NS
    return dict(selected, generation_after=generation, lock_wait_seconds=wait,
                elapsed_ns=elapsed, budget_ns=BUDGET_NS, within_budget=within,
                switch_within_budget=within if selected["changed"] else None,
                module_unchanged=True, build_invoked=False, prune_invoked=False)


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "apply"))
    parser.add_argument("--config", type=Path, default=writer.life.retention.DEFAULT_CONFIG)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--selection-sha256")
    parser.add_argument("--timeout", type=float, default=5, help="Publication lock wait in seconds")
    args = parser.parse_args()
    if (args.action == "apply") != (args.selection_sha256 is not None):
        parser.error("--selection-sha256 is required for apply only")
    os.umask(0o077)
    with redirect_stdout(sys.stderr):
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        options = dict(export=args.export, timeout=args.timeout)
        params = (config, args.destination, args.plan_sha256)
        if args.action == "plan":
            result = plan(*params, **options)
        else:
            result = apply(*params, selection_sha256=args.selection_sha256, **options)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
