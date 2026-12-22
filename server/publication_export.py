"""Publish an enrolled MaxMind pair to a separate, allowlisted HTTP tree.

The writer owns the publication lock through source verification and switch.
The only mutable public pointer is current. Digest directories are append-only.
"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

import publication_authority as authority
import release_retention as retention
from build_cache import output_snapshot, sync_directory
from disk_guard import MIB, require_space
from geobase_release import _json_bytes, sha256

OWNER = ".mmu-export.json"
STORES = retention.STORES
DIRECTORIES = {"snapshots", "releases", "module-releases", ".staging"}
MAX_SIZE = {"geoip": 512 * MIB, "module": 16 * MIB}


def _directory(path, mode=None):
    info = retention.owned_dir(path)
    if (path.resolve() != path or info.st_mode & 0o022 or
            (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
        raise ValueError(f"Unsafe export directory {path}")
    return [info.st_dev, info.st_ino]


def _file(path, mode=None):
    info = retention.owned_file(path)
    if info.st_mode & 0o022 or (mode is not None and stat.S_IMODE(info.st_mode) != mode):
        raise ValueError(f"Unsafe export file {path}")
    return info


def _public_metadata(manifests):
    """Emit only fields required by the client and the legacy version endpoint."""
    public = {}
    for store, latest, name, key, _ in STORES:
        value = manifests[key]
        digest = value["sha256"]
        stamp = value.get("published_at")
        if not isinstance(stamp, str) or value["size_bytes"] > MAX_SIZE[key]:
            raise ValueError("Invalid publication time or payload size")
        stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Missing timezone in publication time")
        public[latest] = _json_bytes({
            "schema_version": 1, "version": digest, "sha256": digest,
            "size_bytes": value["size_bytes"], "published_at": stamp.isoformat(),
            "files": {key: f"{store}/{digest}/{name}",
                      "sha256": f"{store}/{digest}/{name}.sha256"},
        })
        public[name + ".sha256"] = (digest + "\n").encode("ascii")
        if key == "geoip":
            public["version.json"] = _json_bytes(
                {"file": name, "sha256": digest, "updated_at": stamp.isoformat()})
    return public


def _source(root, selected):
    retention.private_transaction_root(root)
    if authority.marker(root) is None:
        raise ValueError("Export requires an enrolled source")
    authority.assert_module_clear(root)
    retention.assert_no_handoff(root)
    retention.assert_no_deletion(root)
    if any(retention.present(root / name) for name in
           (".publication-txn", ".publication-preparing", ".publication-done")):
        raise ValueError("Unresolved GeoIP publication")
    config = {"paths": {"output_geoip_path": str(root / "geoip.dat")}}
    values = {}
    _file(root / "version.json")
    for store, latest, name, key, extra in STORES:
        digest = selected[key]
        if not isinstance(digest, str) or not retention.DIGEST.fullmatch(digest):
            raise ValueError("Expected complete export SHA256")
        release = root / store / digest
        _directory(root / store)
        _directory(release)
        for filename in {name, name + ".sha256", "manifest.json"} | extra:
            _file(release / filename)
        for filename in (latest, name, name + ".sha256"):
            _file(root / filename)
        values[key] = retention.validate_manifest(root / latest, store, name, key, digest)
        if output_snapshot(config, key)[name] != digest:
            raise ValueError("Export payload differs from selected digest")
    return _public_metadata(values)


def _snapshot_id(meta):
    # The canonical manifests bind both payload digests, sizes and timestamps.
    return hashlib.sha256(meta["latest.json"] + meta["module-latest.json"]).hexdigest()


def _verify_files(folder, files):
    _directory(folder, 0o755)
    if set(os.listdir(folder)) != set(files):
        raise ValueError(f"Unexpected export entries in {folder}")
    for name, value in files.items():
        path = folder / name
        size = _file(path, 0o644).st_size
        if isinstance(value, bytes):
            valid = size == len(value) and path.read_bytes() == value
        else:
            digest, expected_size = value
            valid = size == expected_size and sha256(path) == digest
        if not valid:
            raise ValueError(f"Export content mismatch {path}")


def _inspect(destination, source=None):
    identity = _directory(destination, 0o711)
    if set(os.listdir(destination)) != DIRECTORIES | {OWNER, "current"}:
        raise ValueError("Unexpected export layout")
    for name in DIRECTORIES:
        _directory(destination / name, 0o700 if name == ".staging" else 0o755)
    owner = destination / OWNER
    _file(owner, 0o600)
    record = retention.read_json(owner)
    if (record.get("schema_version") != 1 or type(record["schema_version"]) is not int or
            record.get("destination") != str(destination) or record.get("identity") != identity or
            (source is not None and record.get("source") != source)):
        raise ValueError("Export enrollment mismatch")
    pointer = destination / "current"
    st = pointer.lstat()
    if not stat.S_ISLNK(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
        raise ValueError("Invalid export pointer")
    target = os.readlink(pointer)
    if not re.fullmatch("snapshots/[0-9a-f]{64}", target):
        raise ValueError("Invalid export target")
    result = _inspect_snapshot(destination, destination / target)
    if os.readlink(pointer) != target:
        raise ValueError("Export pointer changed during audit")
    return result


def _inspect_snapshot(destination, current):
    _directory(current, 0o755)
    manifests = {}
    payloads = {}
    for store, latest, name, key, _ in STORES:
        _file(current / latest, 0o644)
        value = retention.validate_manifest(current / latest, store, name, key)
        manifests[key] = value
        digest = value["sha256"]
        payloads[name] = (digest, value["size_bytes"])
        _verify_files(destination / store / digest, {
            name: payloads[name], name + ".sha256": (digest + "\n").encode("ascii")})
    meta = _public_metadata(manifests)
    if current.name != _snapshot_id(meta):
        raise ValueError("Export snapshot identity mismatch")
    _verify_files(current, {**meta, **payloads})
    return {"destination": str(destination), "current": str(current),
            "snapshot": current.name, "geoip_sha256": manifests["geoip"]["sha256"],
            "module_sha256": manifests["module"]["sha256"]}


def inspect(destination):
    """Read-only byte verification of the currently served flat and immutable pair."""
    return _inspect(Path(destination))


def _write(path, content, mode):
    with path.open("xb") as out:
        if isinstance(content, bytes):
            out.write(content)
        else:
            with content.open("rb") as src:
                shutil.copyfileobj(src, out, MIB)
        out.flush()
        os.fchmod(out.fileno(), mode)
        os.fsync(out.fileno())


def _install(folder, scratch, files, expected):
    if not retention.present(folder):
        stage = scratch / folder.parent.name
        stage.mkdir(mode=0o700)
        for name, content in files.items():
            _write(stage / name, content, 0o644)
        stage.chmod(0o755)
        sync_directory(stage)
        _verify_files(stage, expected)
        os.rename(stage, folder)
    sync_directory(folder.parent)
    _verify_files(folder, expected)


def preflight(root, destination):
    """Check destination ownership before any preparation or private commit."""
    root, destination = Path(root), Path(destination)
    if (not root.is_absolute() or not destination.is_absolute() or
            destination.resolve() != destination or destination.is_relative_to(root.parent) or
            root.is_relative_to(destination) or destination.is_relative_to("/opt/maxmind-updater")):
        raise ValueError("Unsafe or overlapping export location")
    _directory(destination.parent)
    if retention.present(destination):
        return _inspect(destination, {"root": str(root), "identity": _directory(root)})
    return None


def publish(root, destination, geoip_sha256, module_sha256, *, config=None,
            checkpoint=lambda _: None):
    """Export a verified, committed pair. Caller serializes writers and owns the source lock."""
    root, destination = Path(root), Path(destination)
    previous = preflight(root, destination)
    selected = {"geoip": geoip_sha256, "module": module_sha256}
    meta = _source(root, selected)
    source = {"root": str(root), "identity": _directory(root)}
    snapshot = _snapshot_id(meta)
    initial = previous is None
    if not initial:
        if previous["snapshot"] == snapshot:
            sync_directory(destination)
            sync_directory(destination.parent)
            return dict(previous, changed=False)
    sizes = {name: (root / name).stat().st_size for _, _, name, _, _ in STORES}
    require_space(config if config is not None else {"disk_guard": {"min_free_mb": 10240}},
                  "before public projection", [(destination.parent, 2 * sum(sizes.values()) + MIB)])
    # Build the first tree beside its final name. Unpublished scratch after a kill
    # is never trusted or automatically removed by another invocation.
    base = Path(tempfile.mkdtemp(prefix=".mmu-export-", dir=destination.parent)) if initial else destination
    if initial:
        for name in DIRECTORIES:
            (base / name).mkdir()
            (base / name).chmod(0o700 if name == ".staging" else 0o755)
        record = {"schema_version": 1, "destination": str(destination),
                  "identity": _directory(base), "source": source}
        _write(base / OWNER, _json_bytes(record), 0o600)
        sync_directory(base)
    with tempfile.TemporaryDirectory(dir=base / ".staging") as tmp:
        scratch = Path(tmp)
        flat = dict(meta)
        expected = dict(meta)
        for store, _, name, key, _ in STORES:
            digest = selected[key]
            filename = name + ".sha256"
            flat[name] = root / store / digest / name
            expected[name] = (digest, sizes[name])
            _install(base / store / digest, scratch,
                     {name: flat[name], filename: meta[filename]},
                     {name: expected[name], filename: meta[filename]})
            checkpoint("export-" + key)
        _install(base / "snapshots" / snapshot, scratch, flat, expected)
        checkpoint("export-snapshot")
        os.symlink("snapshots/" + snapshot, scratch / "current")
        checkpoint("export-before-switch")
        if _source(root, selected) != meta or source["identity"] != _directory(root):
            raise ValueError("Source changed during export")
        if not initial and _inspect(destination, source) != previous:
            raise ValueError("Concurrent export switch")
        _inspect_snapshot(base, base / "snapshots" / snapshot)
        if os.readlink(scratch / "current") != "snapshots/" + snapshot:
            raise ValueError("Staged export target changed")
        os.replace(scratch / "current", base / "current")
        sync_directory(scratch)
        sync_directory(base)
    if initial:
        if retention.present(destination):
            raise ValueError("Export destination appeared during staging")
        base.chmod(0o711)
        sync_directory(base)
        os.rename(base, destination)
        sync_directory(destination.parent)
    checkpoint("export-switched")
    result = _inspect(destination, source)
    if result["snapshot"] != snapshot:
        raise ValueError("Unexpected switched export snapshot")
    return dict(result, changed=True)
