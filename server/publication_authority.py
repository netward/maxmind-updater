"""Opt-in cooperative authority guard, not a filesystem security boundary."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import stat
import threading

MARKER = ".publication-authority.json"
SCHEMA = {"schema_version": 1, "mode": "coordinated-isolated"}
_SCOPE = ContextVar("mmu_publication_authority", default=None)


def marker(root):
    root = Path(root).resolve()
    path = root / MARKER
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or
            st.st_nlink != 1 or st.st_mode & 0o077):
        raise ValueError("Unsafe publication authority marker")
    value = json.loads(path.read_text(encoding="utf-8"))
    if value != SCHEMA or type(value.get("schema_version")) is not int:
        raise ValueError("Invalid publication authority marker")
    return path


MODULE_IMPORT = ".module-import"
MODULE_PREP = ".module-intent.preparing"
MODULE_INTENT = ".module-intent.json"
MODULE_APPLY = ".module-apply"


def module_pending(root):
    return any(os.path.lexists(Path(root) / name) for name in
               (MODULE_IMPORT, MODULE_PREP, MODULE_INTENT, MODULE_APPLY))


def assert_module_clear(root):
    if module_pending(root):
        raise ValueError("Unresolved module publication; emergency recovery required")


def require(root, *, legacy=False, module_recovery=False):
    """Check managed root including aliases; unmarked roots unchanged."""
    root = Path(root).resolve()
    if marker(root) is None:
        return
    if legacy:
        raise ValueError("Legacy writer forbidden on coordinated publication")
    scope = _SCOPE.get()
    if (scope is None or scope[0] != os.getpid() or
            scope[1] != threading.get_ident() or scope[2] != root):
        raise ValueError("Publication authority required")
    coordinator, generation = scope[3:]
    coordinator.require("publication")
    if coordinator.read_generation() != generation:
        raise ValueError("Publication authority generation expired")
    if not module_recovery:
        assert_module_clear(root)


@contextmanager
def authorized(coordinator, root, generation):
    """Internal coordinator scope, established only after durable fence."""
    root = Path(root).resolve()
    coordinator.require("publication")
    if (coordinator.directory != root.parent / "coordination" or
            coordinator.read_generation() != generation):
        raise ValueError("Publication authority does not match fence")
    if marker(root) is None:
        yield
        return
    if _SCOPE.get() is not None:
        raise ValueError("Nested publication authority")
    token = _SCOPE.set((os.getpid(), threading.get_ident(), root, coordinator, generation))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def guard_store_path(path):
    """Guard rotation helpers whose destination is public or cold release."""
    path = Path(path).resolve()
    for parent in path.parents:
        if parent.name == "geobase" and marker(parent) is not None:
            require(parent)
            return
        if parent.name == "baseline-store" and marker(parent.parent / "geobase") is not None:
            require(parent.parent / "geobase")
            return
