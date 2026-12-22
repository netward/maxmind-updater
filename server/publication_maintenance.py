#!/usr/bin/env python3
"""Review or apply one bounded retention plan for a coordinated private hot store."""
import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import publication_writer as writer
import disk_guard
from geobase_release import _json_bytes, dat_verification_scope
from publication_authority import authorized
import publication_export as delivery
import publication_migration as migration
import release_leases
import release_retention as retention


def _export(root, export, token):
    edge = delivery.preflight(root, export)
    if (edge is None or edge["geoip_sha256"] != token["geoip"]["geoip.dat"]
            or edge["module_sha256"] != token["module"]["module.txt"]):
        raise ValueError("Missing or stale HTTP export")
    return edge


def _review(locks, export, token, max_remove, now):
    root = locks.base / "geobase"
    edge = _export(root, export, token)
    # Verify both stores in full before even the first deletion. plan_store
    # alone checks metadata but does not hash every historical payload.
    files, _ = migration._snapshot(locks.config, enrolled=True)
    enabled, keep, hours = retention.options(locks.config)
    if not enabled or not disk_guard.settings(locks.config)[0]:
        raise ValueError("Maintenance requires retention and disk guard enabled")
    leases = release_leases.load(root)
    held = {store: {v["digest"] for v in leases.values() if v["store"] == store}
            for store, *_ in retention.STORES}
    held["releases"].add(retention.protected_baseline(root))
    old = retention.read_state(root / retention.STATE_NAME)
    records, deletions, protected = {}, {}, {}
    for spec in retention.STORES:
        pending, selected = retention.plan_store(
            root, spec, old, keep, hours * 3600 * 10**9, now,
            held["releases"], held["module-releases"])
        records.update(pending)
        for path, stamp in selected:
            deletions[str(path.relative_to(root))] = stamp
        protected[spec[0]] = sorted(
            p.name for p in (root / spec[0]).iterdir()
            if str(p.relative_to(root)) not in records and str(p.relative_to(root)) not in deletions)
    # Use the same timestamp as the real transaction, including at a grace boundary.
    count = retention.run(locks.config, dry_run=True, now_ns=now,
                          protect_baseline=True, transactional=True)
    if count != len(deletions):
        raise ValueError("Retention preview disagrees with selection")
    if count > max_remove:
        raise ValueError(f"{count} eligible releases exceed limit {max_remove}")
    if any(v < 0 for stamp in records.values() for v in stamp.values()):
        raise ValueError("Invalid next retention observation")
    state_bytes = len(_json_bytes({"schema_version": 1, "candidates": records}))
    if state_bytes > 16 * disk_guard.MIB:
        raise ValueError("Next retention state would exceed reader limit")
    disk_guard.require_space(locks.config, "retention metadata",
                             [(root, state_bytes + disk_guard.MIB)])
    # Newly observed releases get a real first_seen_ns only on apply. Bind
    # their identities, existing observations and the entire removal set.
    plan = {
        "schema_version": 1, "scope": "coordinated-hot-retention",
        "plan_sha256": locks.expected, "generation": token["generation"],
        "export": edge, "max_remove": max_remove, "keep_last": keep,
        "min_age_hours": hours, "inventory_sha256": migration.plan_sha256(files),
        "observations_sha256": migration.plan_sha256(old),
        "leases_sha256": migration.plan_sha256(leases), "protected": protected,
        "observing": {key: {k: v for k, v in stamp.items() if k != "first_seen_ns"}
                      for key, stamp in records.items()},
        "deletions": deletions,
    }
    return plan, files, records


def run(config, destination, expected_sha256, *, export, max_remove=2, apply=None):
    """Caller owns the global updater lock or an isolated fixture."""
    if type(max_remove) is not int or max_remove < 0:
        raise ValueError("Expected a nonnegative removal limit")
    if apply is not None and (not isinstance(apply, str) or not retention.DIGEST.fullmatch(apply)):
        raise ValueError("Expected the reviewed maintenance SHA256")
    destination, export = Path(destination), Path(export)
    writer._validate_layout(config, destination, export)
    locks = writer.Coordinator(config, destination, expected_sha256)
    root = destination / "geobase"
    with locks.lock("prepare"), dat_verification_scope():
        writer._idle(locks)
        token = writer._state(locks)
        with locks.lock("publication"):
            writer._idle(locks)
            if locks.state() != token:
                raise ValueError("Publication changed before maintenance")
            now = time.time_ns()
            plan, files, records = _review(locks, export, token, max_remove, now)
            digest = migration.plan_sha256(plan)
            generation, removed = token["generation"], 0
            if apply is not None:
                if apply != digest:
                    raise ValueError("Reviewed maintenance plan changed")
                # Keep the publication lock from the decision through postcheck.
                generation = locks.fence()
                with authorized(locks, root, generation):
                    removed = retention.run(locks.config, now_ns=now,
                                            protect_baseline=True, transactional=True)
                remaining, _ = migration._snapshot(locks.config, enrolled=True)
                expected = {name: value for name, value in files.items()
                            if name.rpartition("/")[0] not in plan["deletions"]}
                if (removed != len(plan["deletions"]) or remaining != expected
                        or retention.read_state(root / retention.STATE_NAME) != records):
                    raise ValueError("Retention postcheck failed")
            if (locks.state() != dict(token, generation=generation)
                    or _export(root, export, token) != plan["export"]):
                raise ValueError("Active publication or export changed during maintenance")
            return {"schema_version": 1, "plan": plan, "maintenance_sha256": digest,
                    "applied": apply is not None, "removed": removed, "generation": generation,
                    "promotion_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", type=Path, default=retention.DEFAULT_CONFIG)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True, help="Approved migration digest")
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--max-remove", type=int, default=2)
    parser.add_argument("--apply", metavar="MAINTENANCE_SHA256",
                        help="Apply this exact reviewed plan. Default is review only.")
    args = parser.parse_args()
    import yaml
    os.umask(0o077)
    with writer._global_lock(False), redirect_stdout(sys.stderr):
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        result = run(config, args.destination, args.plan_sha256, export=args.export,
                     max_remove=args.max_remove, apply=args.apply)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
