"""Isolated split-lock contract. Not an installed writer or promotion path.

All participating writers must use this coordinator. The enclosing host
rehearsal holds the legacy global lock solely to protect source evidence.
"""
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import time

import isolated_publication_lifecycle as life
from geobase_release import _atomic_write, _json_bytes, dat_verification_scope

rb = life.rb


class StalePreparation(ValueError):
    pass


class LockTimeout(TimeoutError):
    pass


class SplitLocks:
    def __init__(self, config, store):
        root = life.isolated_root(config, store)
        self.config, self.store = config, store
        self.directory = root.parent / "coordination"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        life.journal.private_dir(self.directory)
        if self.directory.resolve() != self.directory:
            raise ValueError("Unsafe coordination directory")
        self.generation = self.directory / "generation.json"
        self._held = set()
        self._pid = os.getpid()

    @contextmanager
    def lock(self, name, *, timeout=60, on_contended=None):
        if self._pid != os.getpid():
            raise ValueError("Construct a new coordinator after fork")
        if (name not in ("prepare", "publication") or
                isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                not math.isfinite(timeout) or timeout < 0):
            raise ValueError("Invalid lock request")
        if name in self._held or (name == "prepare" and self._held):
            raise ValueError("Lock order is prepare -> publication; no recursion")
        path = self.directory / (name + ".lock")
        start = time.monotonic()
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or
                    st.st_nlink != 1 or st.st_mode & 0o077):
                raise ValueError("Unsafe lock inode")
            notified = False
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not notified and on_contended is not None:
                        notified = True
                        on_contended()
                    remaining = timeout - (time.monotonic() - start)
                    if remaining <= 0:
                        raise LockTimeout("Timed out waiting for " + name)
                    time.sleep(min(0.025, remaining))
            self._held.add(name)
            try:
                yield time.monotonic() - start
            finally:
                self._held.remove(name)
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def require(self, *names):
        if self._pid != os.getpid() or not set(names) <= self._held:
            raise ValueError("Required coordinator lock not held")

    def initialize(self):
        """Explicit initial setup, never call from normal recovery paths."""
        with self.lock("prepare"), self.lock("publication"):
            if rb.present(self.generation):
                self.read_generation()
                return
            _atomic_write(self.generation, _json_bytes({"schema_version": 1, "generation": 0}))
            os.chmod(self.generation, 0o600)
            rb.fsync_dir(self.directory)

    def enable_authority(self):
        """Explicit isolated-only enrollment, never installed production."""
        from publication_authority import MARKER, SCHEMA, marker
        root = life.isolated_root(self.config, self.store)
        with self.lock("prepare"), self.lock("publication"):
            self.state()
            if marker(root) is not None:
                return False
            self.fence()
            # A torn exclusive marker fails closed, not repaired automatically.
            with (root / MARKER).open("xb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(_json_bytes(SCHEMA))
                handle.flush()
                os.fsync(handle.fileno())
            rb.fsync_dir(root)
            return True

    def read_generation(self):
        self.require("publication")
        if life.journal.file_hash(self.generation) is None:
            raise ValueError("Missing generation; explicit initialization required")
        if self.generation.lstat().st_mode & 0o077:
            raise ValueError("Unsafe generation permissions")
        record = json.loads(self.generation.read_text())
        if (not isinstance(record, dict) or set(record) != {"schema_version", "generation"} or
                type(record["schema_version"]) is not int or record["schema_version"] != 1 or
                type(record["generation"]) is not int or record["generation"] < 0):
            raise ValueError("Invalid generation")
        return record["generation"]

    def fence(self):
        """Advance durably BEFORE any writer/recovery; no rollback of epoch."""
        number = self.read_generation() + 1
        # The parent directory is owner-private. Use fixed exclusive stage,
        # removed only while publication lock is held, never as authority.
        stage = self.directory / ".generation-stage"
        if rb.present(stage):
            life.journal.file_hash(stage)
            stage.unlink()
            rb.fsync_dir(self.directory)
        with stage.open("xb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(_json_bytes({"schema_version": 1, "generation": number}))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, self.generation)
        rb.fsync_dir(self.directory)
        return number

    @dat_verification_scope()
    def state(self):
        self.require("publication")
        root = life.isolated_root(self.config, self.store)
        from prepared_release import assert_clear
        from publication_authority import assert_module_clear
        assert_module_clear(root)
        assert_clear(self)
        life.retention.assert_no_handoff(root)
        life.retention.assert_no_deletion(root)
        life.journal.reject_orphans(root)
        if rb.present(root / life.journal.PENDING):
            raise ValueError("Pending journal; emergency recovery required")
        return {"generation": self.read_generation(),
                "pin": life.baseline.inspect(self.config, self.store),
                "geoip": rb.output_snapshot(self.config, "geoip"),
                "module": rb.output_snapshot(self.config, "module")}

    def capture(self):
        self.require("prepare")
        with self.lock("publication"):
            return self.state()

    @dat_verification_scope()
    def commit(self, expected, operation, *, timeout=60):
        """Hold preparation lease through commit; stale plans never run."""
        self.require("prepare")
        with self.lock("publication", timeout=timeout) as wait:
            # Epoch first: cheap stale rejection even when a transaction
            # is pending or the previous writer failed after fencing.
            if expected["generation"] != self.read_generation() or expected != self.state():
                raise StalePreparation("Publication changed during preparation")
            generation = self.fence()
            from publication_authority import authorized
            with authorized(self, life.isolated_root(self.config, self.store), generation):
                result = operation()
            return {"generation": generation, "lock_wait_seconds": wait, "result": result}

    @dat_verification_scope()
    def emergency(self, fixture, *, timeout=60, on_contended=None):
        """Never acquire preparation lock, invalidate even no-op requests."""
        start = time.monotonic()
        with dat_verification_scope() as profile:
            before = dict(profile)
            with self.lock("publication", timeout=timeout, on_contended=on_contended) as wait:
                phase = time.monotonic()
                generation = self.fence()
                fence_seconds = time.monotonic() - phase
                from prepared_release import recover
                phase = time.monotonic()
                from publication_authority import authorized
                with authorized(self, life.isolated_root(self.config, self.store), generation):
                    from module_transaction import recover as recover_module
                    module_start = time.monotonic()
                    module_recovery = recover_module(self)
                    module_recovery_seconds = time.monotonic() - module_start
                    phase = time.monotonic()
                    prepared = recover(self)
                    recovery_seconds = time.monotonic() - phase
                    phase = time.monotonic()
                    result = life.fallback(self.config, self.store, fixture)
                    fallback_seconds = time.monotonic() - phase
            stats = {k: profile[k] - before[k] for k in profile if k != "reuse"}
            stats["reuse"] = profile["reuse"]
        return {"generation": generation, "lock_wait_seconds": wait,
                "elapsed_seconds": round(time.monotonic() - start, 3),
                "fallback": result, "prepared_recovery": prepared,
                "module_recovery": module_recovery,
                "module_recovery_seconds": round(module_recovery_seconds, 6),
                "fence_seconds": round(fence_seconds, 6),
                "prepared_recovery_seconds": round(recovery_seconds, 6),
                "fallback_seconds": round(fallback_seconds, 6),
                "verification": stats}
