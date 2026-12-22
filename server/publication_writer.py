#!/usr/bin/env python3
"""Opt-in MaxMind writer. All public exports come from a complete, verified pair.

The API requires a stable input set under the updater lock or a private offline
copy. The CLI acquires the legacy lock itself or verifies the inherited FD.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

CODE = Path(__file__).resolve().parent
RUNTIME = CODE / "publication-runtime"
if not RUNTIME.is_dir() and CODE.name == "server":
    RUNTIME = CODE.parent / "scripts"
sys.path[:0] = [str(CODE), str(RUNTIME)]

import build_cache
from geobase_release import dat_verification_scope, sha256
from maxmind_data import country_source
import publication_migration as migration
import publication_export as delivery
from publication_authority import authorized, module_pending
import integrated_writer as cycle
import integrated_disposition as disposition
from split_publication_locks import SplitLocks, StalePreparation

r = cycle.r
life, rb = r.life, r.rb
STAGES = ("prepared-inputs", "prepared-module", "prepared-release", "downloaded-module")
LEGACY_LOCK = Path("/run/lock/maxmind-updater.lock")


class Coordinator(SplitLocks):
    """Opening a scheduled writer must never bootstrap a missing installation."""

    def __init__(self, config, destination, expected):
        self.base, self.original, self.expected = Path(destination), config, expected
        if not isinstance(expected, str) or not rb.DIGEST.fullmatch(expected):
            raise ValueError("Missing or invalid installation pin")
        self.verify()
        super().__init__(migration.runtime_config(config, self.base), self.base / "baseline-store")

    def verify(self):
        migration.verify(self.original, self.base, expected_sha256=self.expected)

    @contextmanager
    def lock(self, name, **options):
        self.verify()
        with super().lock(name, **options) as wait:
            self.verify()
            yield wait


def _source(config):
    if country_source(config) != "maxmind" or not build_cache.enabled(config):
        raise ValueError("Coordinated writer requires MaxMind Country and enabled build cache")
    module = config.get("module")
    if not isinstance(module, dict) or module.get("enabled") is not True:
        raise ValueError("Coordinated publication requires explicit module.enabled=true")
    base = Path(config["paths"]["base_dir"])
    if (base.resolve() != base or base == base.parent or
            Path(config["paths"]["output_geoip_path"]) != base / "geobase/geoip.dat"):
        raise ValueError("Expected canonical MaxMind source and legacy output")
    return base


def _separate(a, b):
    if a.is_relative_to(b) or b.is_relative_to(a):
        raise ValueError("Overlapping input, deployment or export paths")


def _idle(locks):
    cycle.reject_replan(locks)
    if any(p.name.startswith(".") or p.name.endswith(".preparing")
           for p in locks.directory.iterdir()):
        raise ValueError("Unresolved coordination record, use explicit recovery")
    if any(rb.present(locks.base / n) for n in STAGES):
        raise ValueError("Interrupted writer workspace, use explicit recovery")


def _state(locks):
    state = locks.capture()
    if state["pin"]["sha256"] != state["geoip"]["geoip.dat"]:
        raise ValueError("Active publication is not pinned MaxMind")
    life.handoff.verify_pin(locks.config, locks.base / "geobase", locks.store, state["pin"])
    r.module.coherent(locks, locks.base / "geobase")
    return state


def _validate_layout(config, destination, export):
    source = _source(config)
    if export.resolve() != export or export.is_relative_to("/opt"):
        raise ValueError("Unsafe export path")
    for a, b in ((source, destination), (source, export), (destination, export)):
        _separate(a, b)
    delivery.preflight(destination / "geobase", export)
    return source


def _prepare(locks, token, source, sources, builder, checkpoint):
    config, base = locks.original, locks.base
    if sources is None:
        sources = base / "downloaded-module"
        r.fetch_sources(sources)
    else:
        sources = Path(sources)
        _separate(base, sources)
        r.check_sources(sources)
    snap, converter, mark = r.prepared.snapshot_inputs(locks, source, config, builder)
    cache = base / "independent-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    rb.fsync_dir(base)
    built = life.run_independent_geoip(snap, config, cache, builder=converter)
    digest = built["sha256"]
    seal = None
    if digest != token["pin"]["sha256"]:
        if any(rb.present(parent / "releases" / digest) for parent in (base / "geobase", locks.store)):
            raise ValueError("Existing inactive GeoIP digest requires explicit reconciliation")
        seal = r.prepared.seal_release(locks, token, config, cache, digest)
    else:
        # A rebuilt manifest may have a later timestamp. Payload and build
        # report must still agree with the verified immutable release.
        local = life.independent_config(config, cache)
        release, manifest = rb.release(cache / "geobase", digest, local)
        previous, pinned = rb.release(locks.store, digest, locks.config)
        if (any(manifest[k] != pinned[k] for k in ("groups", "tags", "size_bytes")) or
                sha256(release / "report.json") != sha256(previous / "report.json")):
            raise ValueError("Same-digest build metadata differs from pinned release")
    mod = r.prepare_module(locks, snap, config, sources)
    stages = {"prepared-inputs", "prepared-module"}
    if sources == base / "downloaded-module":
        stages.add("downloaded-module")
    if seal:
        stages.add("prepared-release")
    cleanup = _stage_files(base, stages, imported=False)
    checkpoint("prepared")
    if cleanup != _stage_files(base, stages, imported=False):
        raise ValueError("Stage changed after preparation")
    if (r.prepared.mark(source, config, builder) != mark or
            r.prepared.mark(snap, config, converter) != mark or
            life.verify_cache(snap, config, cache, builder=converter) != digest or
            r.module_mark(source, config, sources) != mod["fingerprint"]):
        raise ValueError("Input provenance changed during preparation")
    r.verify_module(locks, snap, config, sources, mod)
    return built, seal, mod, mark, sources, stages, cleanup


def _stage_files(base, stages, *, imported):
    # Record only paths owned by this invocation. The two sealed GeoIP
    # subtrees move to immutable stores under the lower transaction.
    entries = {}
    if {n for n in STAGES if rb.present(base / n)} != stages:
        raise ValueError("Unexpected writer stage")
    for name in sorted(stages):
        folder = base / name
        life.journal.private_dir(folder)
        for path in (folder, *sorted(folder.rglob("*"))):
            st = path.lstat()
            private_dir = stat.S_ISDIR(st.st_mode)
            if (st.st_uid != os.geteuid() or st.st_dev != base.stat().st_dev or
                    (not private_dir and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1))):
                raise ValueError("Unsafe writer stage")
            rel = path.relative_to(folder)
            if name == "prepared-release" and rel.parts and rel.parts[0] in ("hot", "cold"):
                if imported:
                    raise ValueError("Uncommitted sealed copy remains")
                continue
            entries[path] = (st.st_dev, st.st_ino, st.st_mode,
                             None if private_dir else (st.st_size, st.st_ctime_ns))
    return entries


def _discard_successful_stages(base, stages, expected):
    if _stage_files(base, stages, imported=True) != expected:
        raise ValueError("Stage changed during publication")
    for path in sorted(expected, key=lambda p: len(p.parts), reverse=True):
        st = path.lstat()
        if (st.st_dev, st.st_ino, st.st_mode) != expected[path][:3]:
            raise ValueError("Replaced writer stage")
        if stat.S_ISDIR(st.st_mode):
            path.rmdir()
        else:
            path.unlink()
    rb.fsync_dir(base)


def run(config, destination, expected_sha256, *, sources, export, builder=build_cache.BUILDER,
        checkpoint=lambda _: None):
    """Build fresh, commit if necessary, audit, then switch the client-facing pair."""
    base, export = Path(destination), Path(export)
    source = _validate_layout(config, base, export)
    locks = Coordinator(config, base, expected_sha256)
    with locks.lock("prepare"), dat_verification_scope():
        _idle(locks)
        token = _state(locks)
        built, geo, mod, mark, selected, stages, cleanup = _prepare(
            locks, token, source, sources, Path(builder), checkpoint)
        module_changed = mod["sha256"] != token["module"]["module.txt"]
        if geo is not None:
            cycle.begin(locks, token, geo, mod, mark)
            cycle.resume(locks, source, config, selected, builder, checkpoint=checkpoint)
        elif module_changed:
            locks.commit(token, lambda: r.module.publish(
                locks, r.sealed_bytes(locks, mod),
                checkpoint=lambda name: checkpoint("module:" + name)))
        final = _state(locks)
        if (final["generation"] != token["generation"] + int(geo is not None) + int(module_changed)
                or final["pin"]["sha256"] != built["sha256"]
                or final["module"]["module.txt"] != mod["sha256"]
                or (geo is None and (final["geoip"] != token["geoip"] or final["pin"] != token["pin"]))
                or (not module_changed and final["module"] != token["module"])):
            raise StalePreparation("Final pair or epoch differs from the admitted transition")
        snap = base / "prepared-inputs"
        audit = life.audit(locks.config, locks.store, snap, config, builder=snap / "converter")
        if audit["module"] != mod["sha256"] or audit["active"] != built["sha256"]:
            raise ValueError("Publication audit did not confirm both endpoints")
        with locks.lock("publication"):
            if locks.state() != final or rb.present(locks.directory / cycle.INTENT):
                raise StalePreparation("Publication changed before export")
            projection = delivery.publish(base / "geobase", export, built["sha256"],
                                          mod["sha256"], config=config, checkpoint=checkpoint)
        _discard_successful_stages(base, stages, cleanup)
        return {"schema_version": 1, "mode": "maxmind", "plan_sha256": expected_sha256,
                "generation": final["generation"], "geoip_sha256": built["sha256"],
                "module_sha256": mod["sha256"], "changed": geo is not None or module_changed,
                "rebuilt": built["rebuilt"], "export": projection, "audit": audit,
                "promotion_authorized": False}


def _quarantine(locks):
    """Preserve interrupted preparation, never consume it as a new request."""
    root = locks.base
    stages = [root / n for n in STAGES if rb.present(root / n)]
    if not stages:
        return None
    for p in stages:
        life.journal.private_dir(p)
    target = Path(tempfile.mkdtemp(prefix="interrupted-", dir=root))
    for p in stages:
        os.rename(p, target / p.name)
        rb.fsync_dir(target)
        rb.fsync_dir(root)
    return str(target)


def recover(config, destination, expected_sha256, *, intent_sha256=None):
    """Explicit local recovery only. Never publish to the export or start a fresh build."""
    locks = Coordinator(config, destination, expected_sha256)
    root = locks.base / "geobase"
    path = locks.directory / cycle.INTENT
    with locks.lock("prepare"), dat_verification_scope():
        cycle.reject_replan(locks)
        allowed = {cycle.INTENT, r.prepared.PREP, r.prepared.INTENT}
        if intent_sha256 is not None:
            allowed.add(disposition.archive_path(locks, intent_sha256).with_suffix(".preparing").name)
        if any((p.name.startswith(".") or p.name.endswith(".preparing")) and p.name not in allowed
               for p in locks.directory.iterdir()):
            raise ValueError("Unknown or uncommitted coordination scratch")
        active = rb.present(path)
        if active:
            if disposition.digest(disposition.read_private(path)) != intent_sha256:
                raise ValueError("Expected exact active intent SHA256")
            record = cycle.load(locks)
        elif intent_sha256 is not None:
            raise ValueError("Selected intent is absent")
        lower = None
        with locks.lock("publication"):
            if module_pending(root) or r.prepared.pending(locks) or life.retention.deletion_pending(root):
                generation = locks.fence()
                with authorized(locks, root, generation):
                    if module_pending(root):
                        lower = r.module.recover(locks)
                    elif r.prepared.pending(locks):
                        lower = r.prepared.recover(locks)
                    else:
                        lower = life.retention.recover_pending(locks.config)
        state = _state(locks)
        action = "reconcile"
        if active:
            try:
                cycle.phase(locks, state, record)
            except StalePreparation:
                original = record["token"]
                if state == dict(original, generation=original["generation"] + 1):
                    # The prior owner may have died between its durable
                    # fence and its very first import journal. Never resume
                    # a one-fence ambiguity. Explicit recovery invalidates
                    # it before using the existing stale disposition rules.
                    r.prepared.check_seal(locks, original, record["geo_seal"])
                    with locks.lock("publication"):
                        if locks.state() != state or cycle.load(locks) != record:
                            raise StalePreparation("Interrupted writer changed")
                        locks.fence()
                disposition.disposition(locks, intent_sha256, config)
                action = "disposition"
            else:
                snap = locks.base / "prepared-inputs"
                # This is explicit completion of one hash-selected old cycle.
                # Revalidate both sealed input sets, never consume later live CSVs.
                cycle.resume(locks, snap, config, snap / "module-sources", snap / "converter")
                action = "resume"
        state = _state(locks)
        with locks.lock("publication"):
            if locks.state() != state or rb.present(path):
                raise StalePreparation("Publication changed before recovery cleanup")
            saved = _quarantine(locks)
        return {"action": action, "generation": state["generation"], "lower": lower,
                "preserved": saved, "export_invoked": False, "promotion_authorized": False}


def retain(config, destination, expected_sha256):
    """Separate, explicit maintenance of the private hot store only."""
    locks = Coordinator(config, destination, expected_sha256)
    with locks.lock("prepare"), dat_verification_scope():
        _idle(locks)
        token = _state(locks)
        if not life.retention.options(config)[0]:
            raise ValueError("Retention disabled in pinned configuration")
        result = locks.commit(token, lambda: life.retention.run(
            locks.config, protect_baseline=True, transactional=True))
        if _state(locks) != dict(token, generation=result["generation"]):
            raise ValueError("Retention changed the active pair")
        return {"removed": result["result"], "generation": result["generation"],
                "promotion_authorized": False}


@contextmanager
def _global_lock(inherited):
    if not inherited:
        with migration._exclusive(LEGACY_LOCK, private=False):
            yield
        return
    # flock operates on an open file description. Re-locking the descriptor
    # inherited from update-all does not release its lock in the parent.
    st = migration._file(LEGACY_LOCK, private=False)
    if not os.path.samestat(os.fstat(9), st):
        raise ValueError("Wrong inherited updater lock")
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not os.path.samestat(LEGACY_LOCK.lstat(), st):
        raise ValueError("Updater lock changed")
    yield


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("check", "run", "recover", "retain"))
    parser.add_argument("--config", type=Path, default=life.retention.DEFAULT_CONFIG)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--intent-sha256")
    parser.add_argument("--inherited-lock", action="store_true")
    args = parser.parse_args()
    if (args.action in ("run", "check")) != (args.export is not None):
        parser.error("--export is required for check and run only")
    if args.intent_sha256 is not None and args.action != "recover":
        parser.error("--intent-sha256 is for explicit recovery only")
    os.umask(0o077)
    with _global_lock(args.inherited_lock), redirect_stdout(sys.stderr):
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        params = (config, args.destination, args.plan_sha256)
        if args.action == "check":
            _validate_layout(config, args.destination, args.export)
            locks = Coordinator(*params)
            with locks.lock("prepare"), dat_verification_scope():
                _idle(locks)
                result = {"generation": _state(locks)["generation"], "mode": "maxmind",
                          "promotion_authorized": False}
        elif args.action == "run":
            result = run(*params, sources=None, export=args.export)
        elif args.action == "recover":
            result = recover(*params, intent_sha256=args.intent_sha256)
        else:
            result = retain(*params)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
