"""Shared cooperative flock contract for private evidence and candidate runs.

Locks keep their original names and scope. No public Publication Lock or
lease registry dependency. Callers must still hold the existing updater
lock wherever required by their workflow. This is not a security boundary
against root or noncooperating processes.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import threading
import fcntl
import os
from pathlib import Path
import stat

NAMES = {"provider": ".sync.lock", "rpki": ".snapshot.lock",
         "candidate": ".candidate.lock"}
_HELD = ContextVar("private_leases", default=())


def validate(st):
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
            or st.st_nlink != 1 or st.st_mode & 0o022):
        raise ValueError("Unsafe private lease inode")


@contextmanager
def private_lease(directory, kind, *, shared=False, create=True):
    """Hold a validated inode with nonblocking shared/exclusive flock.

    Never recreate a missing candidate lease when reading or pruning.
    Existing owner-controlled 0644 lock files are supported in private
    roots. Do not fork children retaining the open descriptor.
    """
    if kind not in NAMES or type(shared) is not bool or type(create) is not bool:
        raise ValueError("Invalid private lease request")
    directory = Path(directory)
    st = directory.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
            or directory.resolve() != directory or st.st_mode & 0o022):
        raise ValueError("Unsafe private lease directory")
    path = directory / NAMES[kind]
    flags = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    flags |= (os.O_CREAT | os.O_RDWR) if create else os.O_RDONLY
    fd = os.open(path, flags, 0o600)
    try:
        initial = os.fstat(fd)
        validate(initial)
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        current = path.lstat()
        validate(current)
        if (initial.st_dev, initial.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("Private lease inode changed")
        if (st.st_dev, st.st_ino) != (directory.lstat().st_dev, directory.lstat().st_ino):
            raise ValueError("Private lease directory changed")
        token = _HELD.set((*_HELD.get(), (os.getpid(), threading.get_ident(),
                                         path, shared, fd)))
        try:
            yield
        finally:
            _HELD.reset(token)
    finally:
        # Close only; explicit LOCK_UN on an inherited descriptor could
        # unlock the parent. Forking while held remains unsupported.
        os.close(fd)


def require_exclusive(directory, kind):
    """Reject an unguarded mutating provider-retention call."""
    path = Path(directory) / NAMES[kind]
    for pid, thread, held, shared, fd in reversed(_HELD.get()):
        if (pid, thread, held, shared) == (os.getpid(), threading.get_ident(), path, False):
            a, b = os.fstat(fd), path.lstat()
            validate(a)
            validate(b)
            if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
                return
    raise ValueError("Exclusive private lease required")
