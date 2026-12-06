#!/usr/bin/env python3
"""Explicitly reactivate a verified immutable release without rebuilding."""
from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path
import shutil
import tempfile

from disk_guard import require_space, MIB
from geobase_release import _atomic_copy, _atomic_write, _json_bytes, sha256, inspect_dat
from release_retention import LOCK, DIGEST, STORES, directory, regular, present, validate_manifest


def context(config, kind):
    output = Path(config["paths"]["output_geoip_path"])
    if not output.is_absolute() or output.name != "geoip.dat":
        raise ValueError("Invalid output_geoip_path")
    root = output.parent
    spec = STORES[0 if kind == "geoip" else 1]
    store, latest, filename, key, _ = spec
    if not directory(root) or not directory(root / store):
        raise ValueError("Unsafe publication directories")
    return root, spec


def verify_release(root, spec, digest):
    store, latest, filename, key, extra = spec
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("Expected a complete lowercase SHA256 release ID")
    release = root / store / digest
    if not directory(release):
        raise ValueError(f"Unsafe release directory: {release}")
    required = {filename, filename + ".sha256", "manifest.json"} | extra
    if {p.name for p in release.iterdir()} != required or not all(
            regular(release / name) for name in required):
        raise ValueError("Unexpected or unsafe release contents")
    manifest = validate_manifest(release / "manifest.json", store, filename, key, digest)
    payload = release / filename
    checksum = release / (filename + ".sha256")
    if (payload.stat().st_size != manifest["size_bytes"] or sha256(payload) != digest or
            checksum.stat().st_size != 65 or checksum.read_bytes() != (digest + "\n").encode()):
        raise ValueError("Immutable release checksum or size mismatch")
    if key == "geoip":
        tags = inspect_dat(payload)
        if sorted(tags) != manifest.get("tags"):
            raise ValueError("GeoIP release tags do not match manifest")
    else:
        text = payload.read_text(encoding="utf-8")
        if not text.startswith("#!name=") or "[Rule]" not in text.splitlines():
            raise ValueError("Invalid Shadowrocket module structure")
    return release, manifest


def list_releases(config, kind):
    root, spec = context(config, kind)
    store, latest, filename, key, _ = spec
    active = validate_manifest(root / latest, store, filename, key)["sha256"]
    for entry in sorted((root / store).iterdir(), key=lambda p: p.name):
        if not DIGEST.fullmatch(entry.name):
            continue
        try:
            if not directory(entry):
                raise ValueError("not a real directory")
            manifest = validate_manifest(entry / "manifest.json", store, filename, key, entry.name)
            print(f"{'*' if entry.name == active else ' '} {entry.name} "
                  f"{manifest.get('published_at', '?')} {manifest['size_bytes']} bytes")
        except (ValueError, OSError):
            print(f"! {entry.name} invalid metadata")
    print("* active; ! invalid metadata; full checksum validation occurs before rollback")


def rollback(config, kind, digest, apply=False):
    root, spec = context(config, kind)
    store, latest, filename, key, _ = spec
    previous = validate_manifest(root / latest, store, filename, key)
    release, manifest = verify_release(root, spec, digest)
    print(f"Rollback {kind}: {previous['sha256']} -> {digest}")
    print("The next normal build can republish a newer release; pause the timer if needed.")
    # The latest manifest is the commit point; stage all replacements first.
    changes = [(filename, release / filename), (filename + ".sha256", release / (filename + ".sha256"))]
    if kind == "geoip":
        if config.get("build", {}).get("write_version_json", True):
            changes.append(("version.json", _json_bytes({
                "file": filename, "sha256": digest, "updated_at": manifest["published_at"]})))
        if present(root / filename) and previous["sha256"] != digest:
            changes.append((filename + ".bak", root / filename))
    changes.append((latest, release / "manifest.json"))
    for name, _ in changes:
        dest = root / name
        if present(dest) and not regular(dest):
            raise ValueError(f"Unsafe rollback destination: {dest}")
    if not apply:
        print("Rollback dry-run: verified target; no files changed")
        return
    budget = sum(len(source) if isinstance(source, bytes) else source.stat().st_size
                 for _, source in changes)
    budget += sum((root / name).stat().st_size for name, _ in changes if present(root / name))
    require_space(config, "before rollback", [(root, budget + MIB)])
    stage = Path(tempfile.mkdtemp(prefix=".rollback-", dir=root))
    committed = []
    preserve = False
    try:
        for index, (name, source) in enumerate(changes):
            target = root / name
            if isinstance(source, bytes):
                _atomic_write(stage / f"new-{index}", source)
            else:
                _atomic_copy(source, stage / f"new-{index}")
            if present(target):
                _atomic_copy(target, stage / f"old-{index}")
        # Invalidate retention eligibility before publishing the old hash.
        os.utime(release, None)
        for index, (name, _) in enumerate(changes):
            os.replace(stage / f"new-{index}", root / name)
            committed.append((index, name))
    except BaseException:
        for index, name in reversed(committed):
            try:
                backup = stage / f"old-{index}"
                if backup.exists():
                    os.replace(backup, root / name)
                else:
                    (root / name).unlink(missing_ok=True)
            except OSError:
                preserve = True
        if preserve:
            print(f"WARNING: rollback recovery incomplete; preserved snapshots at {stage}")
        raise
    finally:
        if not preserve:
            shutil.rmtree(stage)
    print(f"Rollback committed: {kind} {digest}")


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/opt/maxmind-updater/config.yaml"))
    parser.add_argument("kind", choices=("geoip", "module"))
    parser.add_argument("release", nargs="?", help="full SHA256; omit to list releases")
    parser.add_argument("--apply", action="store_true", help="commit the rollback (default dry-run)")
    args = parser.parse_args()
    if args.apply and not args.release:
        parser.error("--apply requires a release SHA256")
    try:
        with LOCK.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
            if args.release:
                rollback(config, args.kind, args.release, args.apply)
            else:
                list_releases(config, args.kind)
    except BlockingIOError:
        raise SystemExit(75)
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"Rollback rejected: {exc}") from exc


if __name__ == "__main__":
    main()
