#!/usr/bin/env python3
"""Stage a MaxMind-only publication alongside the legacy writer.

The CLI holds the legacy lock. API callers must hold the same lock or own
an immutable fixture. Neither enrollment nor retirement changes service
selection, Nginx routing, a source file, or private Candidate eligibility.
"""
import argparse
from contextlib import contextmanager, ExitStack, redirect_stdout
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_cache import output_snapshot
from disk_guard import MIB, require_space
from geobase_release import _json_bytes, sha256, validate_build
from maxmind_data import country_source
import publication_authority as authority
import release_leases
import release_retention as retention


LOCKS = ("prepare.lock", "publication.lock")
GENERATION = "generation.json"
RECEIPT = "migration.json"
APPROVAL = "migration-plan.json"
RETIRED = "retired.json"
BACKUP = "geoip.dat.bak"
PIN = "baseline-pin.json"
# install.sh at 2179fce wrote this notice for /opt/maxmind-updater/geobase.
# It belongs to the old installation and must never enter a new publication.
LEGACY_NOTICE = "README.txt"
LEGACY_NOTICE_SHA256 = "2415f9727d508c236a5b3824cf3e4f79049e0d74142565062c92f2e0b45945ca"


def plan_sha256(plan):
    return hashlib.sha256(_json_bytes(plan)).hexdigest()


def _config_hash(config):
    # Configuration order is significant for the converter, as in build_cache.
    raw = json.dumps(config, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _file(path, *, private=False):
    st = retention.owned_file(path)
    if st.st_mode & (0o077 if private else 0o022):
        raise ValueError(f"Unsafe publication file permissions: {path}")
    return st


def _directory(path, *, private=False):
    st = retention.owned_dir(path, private=private)
    if path.resolve() != path or st.st_mode & 0o022:
        raise ValueError(f"Unsafe publication directory: {path}")
    return st


def _identity(st):
    return {"device": st.st_dev, "inode": st.st_ino}


def _layout(config, destination):
    destination = Path(destination)
    output = Path(config["paths"]["output_geoip_path"])
    root = output.parent
    if (output.name != "geoip.dat" or root.name != "geobase" or root.resolve() != root
            or destination.resolve() != destination or destination == destination.parent
            or destination.is_relative_to(root) or root.is_relative_to(destination)
            or any(destination.is_relative_to(path) for path in
                   ("/opt", "/var/www", "/usr/share/nginx"))):
        raise ValueError("Expected distinct canonical legacy and private publication paths")
    if "base_dir" in config["paths"]:
        source = Path(config["paths"]["base_dir"])
        if (source != root.parent or source.is_relative_to(destination)
                or destination.is_relative_to(source)):
            raise ValueError("Overlapping source or unexpected MaxMind base directory")
    if (country_source(config) not in ("maxmind", "none") or
            any(config.get("build", {}).get(k, True) is not True
                for k in ("write_sha256", "write_version_json"))):
        raise ValueError("Require MaxMind GeoIP and complete flat metadata")
    _directory(destination.parent)
    return root, destination, destination.with_name("." + destination.name + ".migrating")


def runtime_config(config, destination):
    local = deepcopy(config)
    local["paths"]["output_geoip_path"] = str(Path(destination) / "geobase/geoip.dat")
    return local


def _legacy_notice(path):
    before = _file(path)
    if before.st_size != 193:
        raise ValueError("Unexpected legacy README.txt size")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(before, os.fstat(fd)):
            raise ValueError("Legacy README.txt replaced")
        digest = hashlib.sha256(stream.read(before.st_size + 1)).hexdigest()
        if digest != LEGACY_NOTICE_SHA256 or not os.path.samestat(before, _file(path)):
            raise ValueError("Unexpected legacy README.txt content or identity")
    return digest


def _snapshot(config, *, enrolled=False):
    root = Path(config["paths"]["output_geoip_path"]).parent
    _directory(root, private=enrolled)
    if (authority.marker(root) is not None) != enrolled:
        raise ValueError("Unexpected publication authority")
    allowed = {"latest.json", "version.json", "geoip.dat", "geoip.dat.sha256",
               "module-latest.json", "module.txt", "module.txt.sha256", BACKUP,
               "releases", "module-releases", retention.STATE_NAME}
    if enrolled:
        allowed.add(authority.MARKER)
    extra = set(os.listdir(root)) - allowed
    source_only = {}
    if not enrolled and LEGACY_NOTICE in extra:
        source_only[LEGACY_NOTICE] = _legacy_notice(root / LEGACY_NOTICE)
        extra.remove(LEGACY_NOTICE)
    if extra:
        raise ValueError(f"Unrecognized publication entry or incomplete transaction: {min(extra)!a}")
    if retention.present(root / retention.STATE_NAME):
        _file(root / retention.STATE_NAME)
        retention.read_state(root / retention.STATE_NAME)
    for name in allowed - {"releases", "module-releases", BACKUP, retention.STATE_NAME}:
        _file(root / name)
    # Copy historical releases as well. A client may still hold an older manifest.
    files = {}
    for store, latest, filename, key, _ in retention.STORES:
        _directory(root / store)
        for release in (root / store).iterdir():
            hashes = release_leases.release_hashes(root, store, release.name)
            for name, digest in hashes.items():
                _file(release / name)
                files[f"{store}/{release.name}/{name}"] = digest
        current = output_snapshot(config, key)
        digest = current[filename]
        if current[latest] != files[f"{store}/{digest}/manifest.json"]:
            raise ValueError("Flat and immutable manifests differ")
        files.update(current)
    if retention.present(root / BACKUP):
        _file(root / BACKUP)
        files[BACKUP] = sha256(root / BACKUP)
    geo = root / "releases" / files["geoip.dat"]
    checked = validate_build(geo / "geoip.dat", config, geo / "report.json")
    manifest = retention.read_json(geo / "manifest.json")
    if manifest.get("tags") != sorted(checked["dat_groups"]) or manifest.get("groups") != checked["counts"]:
        raise ValueError("Active DAT and immutable report disagree")
    return files, source_only


def _proposal(config, destination):
    root, dest, _ = _layout(config, destination)
    files, source_only = _snapshot(config)
    digest = files["geoip.dat"]
    pin_files = {name: files[f"releases/{digest}/{name}"]
                 for name in retention.release_files(retention.STORES[0])}
    return {
        "schema_version": 1, "mode": "maxmind", "promotion_authorized": False,
        "source": str(root), "source_id": _identity(root.stat()), "destination": str(dest),
        "parent_id": _identity(dest.parent.stat()), "config_sha256": _config_hash(config),
        # Preserve the exact existing plan format for installations without a notice.
        **({"source_only": source_only} if source_only else {}),
        "files": files, "pin": {"schema_version": 1, "sha256": digest, "files": pin_files},
        "copy_bytes": sum((root / name).stat().st_size for name in files)
                      + sum((root / "releases" / digest / name).stat().st_size for name in pin_files),
    }


def plan(config, destination):
    """Inspect an unmarked legacy publication without writing files."""
    _, dest, stage = _layout(config, destination)
    if retention.present(dest) or retention.present(stage):
        raise ValueError("Existing installation or interrupted migration")
    return _proposal(config, dest)


def _write(path, raw):
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    retention.sync_dir(path.parent)


def _copy(src, dest, digest):
    _file(src)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with src.open("rb") as source, dest.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        shutil.copyfileobj(source, out, MIB)
        out.flush()
        os.fsync(out.fileno())
    if sha256(dest) != digest:
        raise ValueError(f"Publication copy mismatch: {dest}")


def _identities(base):
    coord = base / "coordination"
    identities = {name: _identity(_directory(base / name, private=True))
                  for name in (".", "geobase", "baseline-store", "baseline-store/releases", "coordination")}
    for lock in LOCKS:
        st = _file(coord / lock, private=True)
        if st.st_size:
            raise ValueError("Lock contains unexpected data")
        identities[lock] = dict(_identity(st), ctime_ns=st.st_ctime_ns)
    marker = base / "geobase" / authority.MARKER
    if authority.marker(marker.parent) is None or marker.read_bytes() != _json_bytes(authority.SCHEMA):
        raise ValueError("Publication authority marker missing or changed")
    st = marker.stat()
    identities[authority.MARKER] = dict(_identity(st), ctime_ns=st.st_ctime_ns)
    return identities


def _generation(coord):
    path = coord / GENERATION
    _file(path, private=True)
    data = retention.read_json(path)
    if (set(data) != {"schema_version", "generation"} or type(data["schema_version"]) is not int
            or data["schema_version"] != 1 or type(data["generation"]) is not int
            or data["generation"] < 1):
        raise ValueError("Invalid publication generation")
    return data["generation"]


def _receipt(base, proposal):
    return {"schema_version": 1, "mode": "maxmind", "plan_sha256": plan_sha256(proposal),
            "plan": proposal, "identity": _identities(base), "promotion_authorized": False}


def verify(config, destination, *, expected_sha256=None):
    """Validate enrollment before opening any coordinator with O_CREAT.

    The writer verifies current state under its publication lock. Do not
    compare the initial active digest here or block lower journal recovery.
    """
    root, dest, stage = _layout(config, destination)
    _directory(dest, private=True)
    coord = dest / "coordination"
    _directory(coord, private=True)
    if retention.present(stage) or retention.present(coord / RETIRED):
        raise ValueError("Installation incomplete or retired")
    _file(dest / APPROVAL, private=True)
    _file(coord / RECEIPT, private=True)
    approved = retention.read_json(dest / APPROVAL)
    actual = _receipt(dest, approved)
    if (type(approved.get("schema_version")) is not int or approved["schema_version"] != 1
            or approved.get("source") != str(root) or approved.get("destination") != str(dest)
            or approved.get("mode") != "maxmind" or approved.get("promotion_authorized") is not False
            or approved.get("config_sha256") != _config_hash(config)
            or approved.get("parent_id") != _identity(dest.parent.stat())
            or (expected_sha256 is not None and actual["plan_sha256"] != expected_sha256)
            or (coord / RECEIPT).read_bytes() != _json_bytes(actual)):
        raise ValueError("Installation identity or configuration changed")
    _generation(coord)
    return actual


def _check_bootstrap(config, base, approved):
    root = base / "geobase"
    retention.private_transaction_root(root)
    store = base / "baseline-store"
    coord = base / "coordination"
    if (set(os.listdir(base)) != {APPROVAL, "geobase", "baseline-store", "coordination"}
            or set(os.listdir(coord)) != {*LOCKS, GENERATION, RECEIPT}
            or set(os.listdir(store)) != {"releases", PIN}
            or set(os.listdir(store / "releases")) != {approved["pin"]["sha256"]}
            or retention.present(root / retention.STATE_NAME)):
        raise ValueError("Unrecognized entry in bootstrap tree")
    _file(store / PIN, private=True)
    if (_snapshot(runtime_config(config, base), enrolled=True) != (approved["files"], {})
            or retention.protected_baseline(root) != approved["pin"]["sha256"]
            or _generation(base / "coordination") != 1):
        raise ValueError("Initial publication does not match approved bytes")


def apply(config, destination, expected_sha256, *, checkpoint=lambda _: None):
    """Bootstrap once under the enclosing global lock. Nothing is routed."""
    root, dest, stage = _layout(config, destination)
    approved = plan(config, dest)
    if plan_sha256(approved) != expected_sha256:
        raise ValueError("Migration plan changed or was not approved")
    require_space(config, "before publication migration", [(dest.parent, approved["copy_bytes"] + MIB)])
    stage.mkdir(mode=0o700)
    retention.sync_dir(stage.parent)
    _write(stage / APPROVAL, _json_bytes(approved))
    checkpoint("reserved")
    for folder in ("geobase", "baseline-store", "baseline-store/releases", "coordination"):
        (stage / folder).mkdir(mode=0o700)
    public = stage / "geobase"
    store = stage / "baseline-store"
    coord = stage / "coordination"
    for name, digest in approved["files"].items():
        _copy(root / name, public / name, digest)
    pin = approved["pin"]
    for name, digest in pin["files"].items():
        rel = Path("releases") / pin["sha256"] / name
        _copy(public / rel, store / rel, digest)
    _write(store / PIN, _json_bytes(pin))
    checkpoint("copied")
    for lock in LOCKS:
        _write(coord / lock, b"")
    _write(coord / GENERATION, _json_bytes({"schema_version": 1, "generation": 1}))
    _write(public / authority.MARKER, _json_bytes(authority.SCHEMA))
    initial = _receipt(stage, approved)
    _write(coord / RECEIPT, _json_bytes(initial))
    for folder, _, _ in os.walk(stage, topdown=False, onerror=_raise):
        retention.sync_dir(Path(folder))
    checkpoint("before-commit")
    _check_bootstrap(config, stage, approved)
    _file(coord / RECEIPT, private=True)
    _file(stage / APPROVAL, private=True)
    if (_proposal(config, dest) != approved or retention.present(dest)
            or _receipt(stage, approved) != initial
            or (coord / RECEIPT).read_bytes() != _json_bytes(initial)
            or (stage / APPROVAL).read_bytes() != _json_bytes(approved)):
        raise ValueError("Installation changed before commit")
    os.rename(stage, dest)
    retention.sync_dir(dest.parent)
    checkpoint("committed")
    return verify(config, dest, expected_sha256=expected_sha256)


def _raise(error):
    raise error


def abort(config, destination, expected_sha256):
    """Preserve exactly the reviewed pre-commit stage for investigation."""
    root, dest, stage = _layout(config, destination)
    if retention.present(dest) or not retention.present(stage):
        raise ValueError("No abortable migration")
    _directory(stage, private=True)
    _file(stage / APPROVAL, private=True)
    proposal = retention.read_json(stage / APPROVAL)
    if (plan_sha256(proposal) != expected_sha256 or proposal.get("source") != str(root)
            or proposal.get("destination") != str(dest)
            or proposal.get("config_sha256") != _config_hash(config)):
        raise ValueError("Aborted migration identity mismatch")
    quarantine = Path(tempfile.mkdtemp(prefix=stage.name + ".aborted-", dir=dest.parent))
    os.rename(stage, quarantine / "stage")
    retention.sync_dir(quarantine)
    retention.sync_dir(dest.parent)
    return {"quarantine": str(quarantine / "stage"), "plan_sha256": expected_sha256,
            "promotion_authorized": False}


@contextmanager
def _exclusive(path, *, private=True):
    before = _file(path, private=private)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for st in (before, _file(path, private=private)):
            if not os.path.samestat(st, os.fstat(fd)):
                raise ValueError(f"Lock replaced: {path}")
        yield
    finally:
        os.close(fd)


def rollback(config, destination, expected_sha256):
    """Permanently retire a coherent installation. Never rewrite endpoints."""
    _, dest, _ = _layout(config, destination)
    if not isinstance(expected_sha256, str) or not retention.DIGEST.fullmatch(expected_sha256):
        raise ValueError("Explicit plan SHA256 required to retire an installation")
    verify(config, dest, expected_sha256=expected_sha256)
    coord = dest / "coordination"
    with ExitStack() as stack:
        for name in LOCKS:
            stack.enter_context(_exclusive(coord / name))
        record = verify(config, dest, expected_sha256=expected_sha256)
        stages = ("prepared-inputs", "prepared-module", "prepared-release", "downloaded-module")
        if (_proposal(config, dest) != record["plan"]
                or any(p.name.startswith(".") or p.name.endswith(".preparing") for p in coord.iterdir())
                or any(retention.present(dest / name) for name in stages)):
            raise ValueError("Legacy source changed or unresolved publication intent")
        root = dest / "geobase"
        current, _ = _snapshot(runtime_config(config, dest), enrolled=True)
        if retention.protected_baseline(root) != current["geoip.dat"]:
            raise ValueError("Cannot retire a mismatched pin")
        release_leases.load(root)
        retired = {"schema_version": 1, "plan_sha256": record["plan_sha256"],
                   "generation": _generation(coord), "promotion_authorized": False,
                   "geoip": current["geoip.dat"], "module": current["module.txt"]}
        # Existence alone disables verification, even if an interrupted write is torn.
        _write(coord / RETIRED, _json_bytes(retired))
        return retired


def main():
    import yaml
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "apply", "verify", "abort", "rollback"))
    parser.add_argument("--config", type=Path, default=retention.DEFAULT_CONFIG)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    if args.action != "plan" and not retention.DIGEST.fullmatch(args.plan_sha256 or ""):
        parser.error("Provide the approved --plan-sha256")
    try:
        with _exclusive(retention.LOCK, private=False), redirect_stdout(sys.stderr):
            config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
            if args.action == "plan":
                draft = plan(config, args.destination)
                result = {"plan": draft, "plan_sha256": plan_sha256(draft)}
            elif args.action == "verify":
                result = verify(config, args.destination, expected_sha256=args.plan_sha256)
            else:
                command = {"apply": apply, "abort": abort, "rollback": rollback}[args.action]
                result = command(config, args.destination, args.plan_sha256)
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        parser.exit(1, f"Publication migration refused: {exc}\n")


if __name__ == "__main__":
    main()
