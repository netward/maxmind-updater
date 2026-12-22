"""Public migration uses disposable MaxMind-only stores. Never touch /opt or services."""
from contextlib import redirect_stdout
from copy import deepcopy
import fcntl
import io
import json
import os
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "scripts"))
import publication_migration as migration
import test_durable_publication_journal as fixtures
from publication_authority import require
from release_retention import protected_baseline
from split_publication_locks import SplitLocks


# install.sh at 2179fce, with the original default GEOBASE_DIR.
INSTALLER_README = (
    b"This directory is used by maxmind-updater for storing distributable GeoIP files.\n\n"
    b"Expected files after update:\n- geoip.dat\n- geoip.dat.sha256\n- version.json\n\n"
    b"Path:\n/opt/maxmind-updater/geobase\n"
)


class PublicationMigrationTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DurableJournalTests()
        with redirect_stdout(io.StringIO()):
            self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.source = self.f.root
        self.config = self.f.config
        self.dst = self.f.base / "new"
        self.coord = self.dst / "coordination"
        self.live = self.dst / "geobase"
        self.prior = fixtures.files(self.source)
        self.p = migration.plan(self.config, self.dst)
        self.digest = migration.plan_sha256(self.p)

    def enroll(self):
        return migration.apply(self.config, self.dst, self.digest)

    def verify(self):
        return migration.verify(self.config, self.dst, expected_sha256=self.digest)

    def test_installer_readme_is_pinned_only_in_source(self):
        self.assertNotIn("source_only", self.p)
        path = self.source / "README.txt"
        path.write_bytes(INSTALLER_README)
        path.chmod(0o644)
        before = path.stat()
        plan = migration.plan(self.config, self.dst)
        self.assertEqual(plan["source_only"], {"README.txt": migration.sha256(path)})
        self.assertEqual(plan["files"], self.p["files"])
        self.assertEqual(plan["copy_bytes"], self.p["copy_bytes"])
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.enroll()
        self.digest = migration.plan_sha256(plan)
        self.assertEqual(self.enroll(), self.verify())
        self.assertFalse((self.live / path.name).exists())
        migration.rollback(self.config, self.dst, self.digest)
        self.assertEqual(path.read_bytes(), INSTALLER_README)
        self.assertTrue(os.path.samestat(before, path.stat()))
        self.assertEqual(before.st_ctime_ns, path.stat().st_ctime_ns)

    def test_reject_lookalike_readme_and_unsafe_objects(self):
        path = self.source / "README.txt"
        other = self.f.base / "other.txt"
        other.write_bytes(INSTALLER_README)
        for data in (b"", INSTALLER_README + b"\n", b"!" + INSTALLER_README[1:]):
            with self.subTest(length=len(data)):
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "README"):
                    migration.plan(self.config, self.dst)
                path.unlink()
        path.write_bytes(INSTALLER_README)
        path.chmod(0o666)
        with self.assertRaises(ValueError):
            migration.plan(self.config, self.dst)
        path.unlink()
        for create in (lambda: path.symlink_to(other), lambda: os.link(other, path),
                       lambda: os.mkfifo(path), path.mkdir):
            create()
            with self.assertRaises(ValueError):
                migration.plan(self.config, self.dst)
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
        self.assertFalse(self.dst.exists())

    def test_readme_removed_during_copy_blocks_commit(self):
        path = self.source / "README.txt"
        path.write_bytes(INSTALLER_README)
        pin = migration.plan_sha256(migration.plan(self.config, self.dst))

        def drop(point):
            if point == "before-commit":
                path.unlink()

        with self.assertRaisesRegex(ValueError, "changed before commit"):
            migration.apply(self.config, self.dst, pin, checkpoint=drop)
        self.assertFalse(self.dst.exists())

    def test_readme_remains_forbidden_in_enrolled_tree(self):
        self.enroll()
        (self.live / "README.txt").write_bytes(INSTALLER_README)
        with self.assertRaisesRegex(ValueError, "Unrecognized.*README"):
            migration.rollback(self.config, self.dst, self.digest)
        self.assertFalse((self.coord / migration.RETIRED).exists())

    def test_legacy_readme_never_masks_unknown_files_or_pending_transactions(self):
        (self.source / "README.txt").write_bytes(INSTALLER_README)
        for name in (".publication-txn", ".module-intent.json", "README.txt.bak", "bad\nname"):
            path = self.source / name
            path.write_bytes(b"untouched")
            with self.assertRaises(ValueError) as error:
                migration.plan(self.config, self.dst)
            self.assertIn(ascii(name), str(error.exception))
            self.assertNotIn("\n", str(error.exception))
            self.assertEqual(path.read_bytes(), b"untouched")
            path.unlink()
        self.assertFalse(self.dst.exists())

    def test_read_only_plan_and_fenced_enrollment(self):
        self.assertFalse(self.dst.exists())
        self.assertEqual(self.p, migration.plan(self.config, self.dst))
        self.assertFalse(self.p["promotion_authorized"])
        installed = self.enroll()
        self.assertEqual(self.digest, installed["plan_sha256"])
        self.assertEqual(self.verify(), installed)
        self.assertEqual(self.prior, fixtures.files(self.source))
        for rel, payload in self.prior.items():
            copy = self.live / rel
            self.assertEqual(copy.read_bytes(), payload)
            self.assertNotEqual(copy.stat().st_ino, (self.source / rel).stat().st_ino)
        self.assertEqual(protected_baseline(self.live), self.f.active)
        store = self.dst / "baseline-store"
        backup = store / "releases" / self.f.active / "geoip.dat"
        self.assertNotEqual(backup.stat().st_ino, (self.live / "releases" / self.f.active / "geoip.dat").stat().st_ino)
        with self.assertRaisesRegex(ValueError, "Legacy writer"):
            require(self.live, legacy=True)
        config = migration.runtime_config(self.config, self.dst)
        self.assertEqual(self.config["paths"]["output_geoip_path"], str(self.source / "geoip.dat"))
        locks = SplitLocks(config, store)
        with locks.lock("prepare"):
            token = locks.capture()
            self.assertEqual(token["generation"], 1)
            locks.commit(token, lambda: require(self.live))
            self.assertEqual(locks.capture()["generation"], 2)
        self.assertEqual(self.verify(), installed)
        with self.assertRaises(ValueError):
            self.enroll()
        self.assertEqual(self.verify(), installed)

    def test_changed_plan_source_or_destination_refused_before_creation(self):
        with self.assertRaises(ValueError):
            migration.apply(self.config, self.dst, "0" * 64)
        with self.assertRaises(ValueError):
            migration.apply(self.config, self.f.base / "other", self.digest)
        (self.source / "geoip.dat.bak").write_bytes(b"drift")
        with self.assertRaises(ValueError):
            self.enroll()
        self.assertFalse(self.dst.exists())

    def test_bad_inactive_release_is_never_transferred(self):
        (self.source / "releases" / self.f.old / "geoip.dat").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            migration.plan(self.config, self.dst)

    def test_missing_and_replaced_lock_never_reinitialized(self):
        self.enroll()
        path = self.coord / "publication.lock"
        path.rename(self.coord / "old-lock")
        with self.assertRaises((ValueError, OSError)):
            self.verify()
        self.assertFalse(path.exists())
        path.touch(mode=0o600)
        with self.assertRaises(ValueError):
            self.verify()

    def test_missing_epoch_and_boolean_schema_fail_closed(self):
        self.enroll()
        path = self.coord / "generation.json"
        path.unlink()
        with self.assertRaises((ValueError, OSError)):
            self.verify()
        with self.assertRaises(ValueError):
            self.enroll()
        self.assertFalse(path.exists())
        for n in (False, True, 0, -1):
            path.write_text(json.dumps({"schema_version": 1, "generation": n}))
            path.chmod(0o600)
            with self.assertRaises(ValueError):
                self.verify()

    def test_configuration_identity_and_pin_mismatch(self):
        self.enroll()
        with self.assertRaises(ValueError):
            migration.verify(self.config, self.dst, expected_sha256="0" * 64)
        changed = deepcopy(self.config)
        changed["groups"]["new"] = {}
        with self.assertRaises(ValueError):
            migration.verify(changed, self.dst)

    def test_refuse_source_symlink_hardlink_and_unfinished_journal(self):
        with self.assertRaises(ValueError):
            migration.plan(self.config, self.source / "new")
        nested = deepcopy(self.config)
        nested["paths"]["base_dir"] = str(self.source.parent)
        with self.assertRaisesRegex(ValueError, "Overlapping source"):
            migration.plan(nested, self.dst)
        alias = self.f.base / "alias"
        alias.symlink_to(self.source)
        with self.assertRaises(ValueError):
            migration.plan(self.config, alias / "new")
        txn = self.source / ".publication-txn"
        txn.mkdir()
        with self.assertRaises(ValueError):
            self.enroll()
        txn.rmdir()
        os.link(self.source / "geoip.dat", self.f.base / "substitute")
        with self.assertRaises(ValueError):
            self.enroll()
        self.assertFalse(self.dst.exists())

    def crash(self, checkpoint):
        pid = os.fork()
        if pid == 0:
            try:
                def kill(point):
                    if point == checkpoint:
                        os.kill(os.getpid(), signal.SIGKILL)
                migration.apply(self.config, self.dst, self.digest, checkpoint=kill)
            except BaseException:
                os._exit(1)
            os._exit(2)
        _, code = os.waitpid(pid, 0)
        self.assertTrue(os.WIFSIGNALED(code))
        self.assertEqual(os.WTERMSIG(code), signal.SIGKILL)
        self.assertEqual(self.prior, fixtures.files(self.source))

    def test_crash_before_commit_needs_explicit_abort(self):
        self.crash("before-commit")
        self.assertFalse(self.dst.exists())
        with self.assertRaises(ValueError):
            self.enroll()
        with self.assertRaises(ValueError):
            migration.abort(self.config, self.dst, "0" * 64)
        result = migration.abort(self.config, self.dst, self.digest)
        self.assertTrue(Path(result["quarantine"]).is_dir())
        self.assertFalse(self.dst.exists())
        self.assertEqual(self.enroll(), self.verify())

    def test_crash_after_commit_does_not_repeat_bootstrap(self):
        self.crash("committed")
        self.assertEqual(self.verify()["plan_sha256"], self.digest)
        with self.assertRaises(ValueError):
            self.enroll()

    def test_rollback_refuses_lock_contention_and_unresolved_intent(self):
        self.enroll()
        for name in ("prepare.lock", "publication.lock"):
            with (self.coord / name).open("rb") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    migration.rollback(self.config, self.dst, self.digest)
        scratch = self.dst / "prepared-inputs"
        scratch.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            migration.rollback(self.config, self.dst, self.digest)
        scratch.rmdir()
        (self.coord / ".integrated-cycle.json").touch()
        with self.assertRaises(ValueError):
            migration.rollback(self.config, self.dst, self.digest)
        self.verify()

    def test_rollback_is_terminal_keeps_publications_and_epoch(self):
        self.enroll()
        prior = fixtures.files(self.live)
        stamp = (self.coord / "generation.json").read_bytes()
        record = migration.rollback(self.config, self.dst, self.digest)
        self.assertFalse(record["promotion_authorized"])
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(ValueError):
            self.enroll()
        self.assertEqual(stamp, (self.coord / "generation.json").read_bytes())
        self.assertEqual(prior, fixtures.files(self.live))
        self.assertEqual(self.prior, fixtures.files(self.source))

    def test_changed_source_between_copy_and_commit_preserves_stage(self):
        def drift(point):
            if point == "before-commit":
                (self.source / "geoip.dat.bak").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "changed before commit"):
            migration.apply(self.config, self.dst, self.digest, checkpoint=drift)
        self.assertFalse(self.dst.exists())
        result = migration.abort(self.config, self.dst, self.digest)
        self.assertTrue(Path(result["quarantine"]).is_dir())
        self.assertEqual((self.source / "geoip.dat.bak").read_bytes(), b"other")

    def test_injected_unapproved_entries_fail_before_commit(self):
        def insert(point):
            if point == "before-commit":
                staged = self.dst.with_name("." + self.dst.name + ".migrating")
                (staged / "coordination/.safe-replan.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unrecognized entry"):
            migration.apply(self.config, self.dst, self.digest, checkpoint=insert)
        self.assertFalse(self.dst.exists())

    def test_modified_marker_and_changed_source_block_rollback(self):
        self.enroll()
        with self.assertRaises(ValueError):
            migration.rollback(self.config, self.dst, None)
        (self.source / "geoip.dat.bak").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Legacy source changed"):
            migration.rollback(self.config, self.dst, self.digest)
        self.verify()
        marker = self.live / ".publication-authority.json"
        original = self.dst / "previous-marker"
        marker.rename(original)
        marker.write_bytes(original.read_bytes())
        marker.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.verify()

    def test_cli_lock_contention_and_machine_readable_output(self):
        path = self.f.base / "config.yaml"
        path.write_text(json.dumps(self.config))
        lock = self.f.base / "legacy.lock"
        lock.touch(mode=0o600)
        argv = ["publication_migration.py", "plan", "--config", str(path),
                "--destination", str(self.dst)]
        out = io.StringIO()
        with patch.object(migration.retention, "LOCK", lock), patch.object(sys, "argv", argv), \
                redirect_stdout(out):
            with lock.open("rb") as f, patch.object(sys, "stderr", io.StringIO()):
                fcntl.flock(f, fcntl.LOCK_EX)
                with self.assertRaises(SystemExit) as exc:
                    migration.main()
                self.assertEqual(exc.exception.code, 1)
            migration.main()
        self.assertEqual(json.loads(out.getvalue()), {"plan": self.p, "plan_sha256": self.digest})
        self.assertFalse(self.dst.exists())

    def test_disk_guard_before_any_staging(self):
        with patch.object(migration, "require_space", side_effect=ValueError("budget")):
            with self.assertRaisesRegex(ValueError, "budget"):
                self.enroll()
        self.assertFalse(self.dst.exists())
        self.assertEqual(self.prior, fixtures.files(self.source))


if __name__ == "__main__":
    unittest.main()
