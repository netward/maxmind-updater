"""Durable named leases for existing immutable releases in enrolled roots.

The registry is scoped to one canonical isolated publication root. Active
manifests, baseline pins and unresolved transaction intents remain the
authoritative implicit protections; this registry adds explicit holds.
No lease expiry or private Candidate promotion is implied.
"""
import os
from pathlib import Path
import re
import stat

from geobase_release import _atomic_write, _json_bytes, sha256
from publication_authority import marker, require
import release_retention as retention

NAME = "release-leases.json"
PREP = ".release-leases.preparing"
LEASE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}")
SPECS = {spec[0]: spec for spec in retention.STORES}


def directory(root):
    root = Path(root)
    retention.private_transaction_root(root)
    path = root.parent / "coordination"
    retention.owned_dir(path, private=True)
    if path.resolve() != path:
        raise ValueError("Unsafe release lease registry directory")
    return path


def file(path):
    st = retention.owned_file(path)
    if st.st_mode & 0o077:
        raise ValueError("Unsafe release lease registry permissions")


def release_hashes(root, store, digest):
    if (not isinstance(store, str) or store not in SPECS or
            not isinstance(digest, str) or not retention.DIGEST.fullmatch(digest)):
        raise ValueError("Invalid leased release identity")
    spec = SPECS[store]
    parent = root / store
    path = parent / digest
    for folder in (parent, path):
        st = retention.owned_dir(folder)
        if folder.resolve() != folder or st.st_mode & 0o022:
            raise ValueError("Unsafe leased release directory")
    names = retention.release_files(spec)
    if {p.name for p in path.iterdir()} != names:
        raise ValueError("Invalid leased release layout")
    hashes = {}
    for name in sorted(names):
        retention.owned_file(path / name)
        hashes[name] = sha256(path / name)
    filename = spec[2]
    manifest = retention.validate_manifest(path / "manifest.json", store, filename, spec[3], digest)
    if (hashes[filename] != digest or (path / filename).stat().st_size != manifest["size_bytes"] or
            (path / (filename + ".sha256")).read_bytes() != (digest + "\n").encode("ascii")):
        raise ValueError("Invalid leased release bytes")
    return hashes


def load(root):
    """Validate all acknowledged leases before permitting a retention plan."""
    root = Path(root)
    if marker(root) is None:
        return {}
    base = directory(root)
    stage, path = base / PREP, base / NAME
    if retention.present(stage):
        file(stage)
    if not retention.present(path):
        return {}
    file(path)
    record = retention.read_json(path)
    if (set(record) != {"schema_version", "leases"} or
            type(record["schema_version"]) is not int or record["schema_version"] != 1 or
            not isinstance(record["leases"], dict)):
        raise ValueError("Invalid release lease registry")
    leases = record["leases"]
    checked = {}
    for key, entry in leases.items():
        if (not LEASE_ID.fullmatch(key) or not isinstance(entry, dict) or
                set(entry) != {"store", "digest", "files"}):
            raise ValueError("Invalid release lease record")
        store, digest = entry["store"], entry["digest"]
        if (not isinstance(store, str) or store not in SPECS or
                not isinstance(digest, str) or not retention.DIGEST.fullmatch(digest)):
            raise ValueError("Invalid leased release identity")
        identity = (store, digest)
        if identity not in checked:
            checked[identity] = release_hashes(root, store, digest)
        if entry["files"] != checked[identity]:
            raise ValueError("Leased release hash mismatch")
    return leases


def protected_sets(root):
    result = {name: set() for name in SPECS}
    for entry in load(root).values():
        result[entry["store"]].add(entry["digest"])
    return result


def writable(root):
    root = Path(root)
    if marker(root) is None:
        raise ValueError("Release leases require enrolled root")
    require(root)
    retention.assert_no_handoff(root)
    retention.assert_no_deletion(root)
    if any(retention.present(root / name) for name in
           (".publication-preparing", ".publication-txn", ".publication-done")):
        raise ValueError("Unresolved publication journal")
    base = directory(root)
    if any(retention.present(base / name) for name in
           (".prepared-import.json", ".prepared-import.preparing")):
        raise ValueError("Unresolved prepared import")
    return base


def save(base, leases, checkpoint):
    stage, path = base / PREP, base / NAME
    # A previous interrupted write cannot have acknowledged a new lease.
    # Only the durable registry, not a partially written stage, is authority.
    if retention.present(stage):
        file(stage)
        stage.unlink()
        retention.sync_dir(base)
    with stage.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(_json_bytes({"schema_version": 1, "leases": leases}))
        handle.flush()
        os.fsync(handle.fileno())
    retention.sync_dir(base)
    checkpoint("lease-preparing")
    os.replace(stage, path)
    retention.sync_dir(base)
    checkpoint("lease-committed")


def reset_grace(root, store, digest):
    # Reset BEFORE acknowledging acquisition or release. Interruption here
    # only postpones deletion; it cannot shorten an acknowledged hold.
    path = root / retention.STATE_NAME
    records = retention.read_state(path)
    name = store + "/" + digest
    if name in records:
        del records[name]
        _atomic_write(path, _json_bytes({"schema_version": 1, "candidates": records}))
        retention.sync_dir(root)


def acquire(root, key, store, digest, *, checkpoint=lambda _: None):
    root = Path(root)
    base = writable(root)
    if not isinstance(key, str) or not LEASE_ID.fullmatch(key):
        raise ValueError("Invalid lease ID")
    leases = load(root)
    entry = {"store": store, "digest": digest, "files": release_hashes(root, store, digest)}
    if key in leases:
        if leases[key] != entry:
            raise ValueError("Lease ID already bound to another release")
        return False
    reset_grace(root, store, digest)
    leases[key] = entry
    save(base, leases, checkpoint)
    return True


def release(root, key, store, digest, *, checkpoint=lambda _: None):
    root = Path(root)
    base = writable(root)
    if (not isinstance(key, str) or not LEASE_ID.fullmatch(key) or
            not isinstance(store, str) or store not in SPECS or
            not isinstance(digest, str) or not retention.DIGEST.fullmatch(digest)):
        raise ValueError("Invalid lease release request")
    leases = load(root)
    if key not in leases:
        return False
    entry = leases[key]
    if (entry["store"], entry["digest"]) != (store, digest):
        raise ValueError("Lease identity mismatch")
    reset_grace(root, store, digest)
    del leases[key]
    save(base, leases, checkpoint)
    return True
