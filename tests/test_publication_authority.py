"""Authority opt-in, durable marker and actual fenced mutation."""
from pathlib import Path
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_publication_authority as rehearsal
import test_pin_rotation as fixtures
from publication_authority import MARKER, require
from split_publication_locks import SplitLocks


class PublicationAuthorityTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        rehearsal.mode.apply(f.config, f.store, f.surrogate, "maxmind")
        return f

    def test_authority_lifecycle(self):
        f = self.fresh()
        result = rehearsal.exercise(f.config, f.store, f.surrogate, f.source_config,
                                    f.workspace, f.new, "authority")
        self.assertEqual(len(result["blocked_writers"]), 13)
        self.assertEqual(result["active"], f.new)
        self.assertEqual(result["emergency"]["generation"], 4)

    def test_marker_fails_closed(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        locks.enable_authority()
        path = f.root / MARKER
        path.write_text("invalid")
        with self.assertRaises(ValueError):
            require(f.root)
        path.unlink()
        path.symlink_to(f.workspace / "report.json")
        with self.assertRaisesRegex(ValueError, "Unsafe publication authority marker"):
            require(f.root)

    def test_alias_and_fork_cannot_inherit_authority(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        locks.enable_authority()
        alias = f.root.parent / "alias"
        alias.symlink_to(f.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "authority required"):
            require(alias)
        with locks.lock("prepare"):
            token = locks.capture()
            def operation():
                require(f.root)
                pid = os.fork()
                if pid == 0:
                    try:
                        require(f.root)
                    except ValueError:
                        os._exit(0)
                    os._exit(1)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(status, 0)
            locks.commit(token, operation)
        with self.assertRaisesRegex(ValueError, "authority required"):
            require(f.root)

    def test_legacy_forbidden_even_inside_fence(self):
        f = self.fresh()
        locks = SplitLocks(f.config, f.store)
        locks.initialize()
        locks.enable_authority()
        with locks.lock("prepare"):
            token = locks.capture()
            with self.assertRaisesRegex(ValueError, "Legacy writer forbidden"):
                locks.commit(token, lambda: rehearsal.publish_module(b"bad", f.root))
        self.assertEqual(rehearsal.baseline.inspect(f.config, f.store), f.pin)
