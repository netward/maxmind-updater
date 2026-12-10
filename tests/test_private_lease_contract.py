from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_private_leases as r
import test_pin_rotation as fixtures
from private_lease import private_lease, require_exclusive
import managed_candidate as mc


class PrivateLeaseContractTests(unittest.TestCase):
    def test_isolated_contention_and_emergency(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        r.life.mode.apply(f.config, f.store, f.surrogate, "maxmind")
        report = r.exercise(f.config, f.store, f.surrogate,
                            f.source_config, f.workspace, f.new, "private-leases")
        self.assertTrue(all(report["blocked_writers"].values()))
        self.assertEqual(report["locks_reacquired"], 3)

    def test_unsafe_inodes_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ".sync.lock"
            path.touch()
            other = root / "alias"
            os.link(path, other)
            with self.assertRaisesRegex(ValueError, "Unsafe private lease inode"):
                with private_lease(root, "provider"):
                    pass
            other.unlink()
            path.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "Unsafe private lease inode"):
                with private_lease(root, "provider"):
                    pass
            path.unlink()
            path.symlink_to(root / "absent")
            with self.assertRaises(OSError):
                with private_lease(root, "provider"):
                    pass
            path.unlink()
            os.mkfifo(path)
            with self.assertRaisesRegex(ValueError, "Unsafe private lease inode"):
                with private_lease(root, "provider"):
                    pass

    def test_no_missing_candidate_lock_recreated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                with private_lease(root, "candidate", shared=True, create=False):
                    pass
            self.assertFalse((root / ".candidate.lock").exists())

    def test_provider_prune_requires_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = r.sp.store(Path(tmp))
            conf = {"provider_maintenance": {"retention_enabled": True}}
            with self.assertRaisesRegex(ValueError, "Exclusive private lease required"):
                r.sp.retention(directory, conf, False)
            with r.sp.generation_lock(directory, shared=True):
                with self.assertRaisesRegex(ValueError, "Exclusive private lease required"):
                    r.sp.retention(directory, conf, False)
            with r.sp.generation_lock(directory):
                require_exclusive(directory, "provider")
            with self.assertRaisesRegex(ValueError, "Exclusive private lease required"):
                require_exclusive(directory, "provider")

    def test_managed_candidate_holds_bundle_until_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = r.candidate(root, "old", 1000000000) / "candidate"
            config = {"candidate_build": {"enabled": True}, "groups": {}}
            with patch.object(mc, "execute_with_evidence", return_value=bundle):
                with mc.prepared_candidate(root, root, config) as actual:
                    self.assertEqual(actual, bundle)
                    with self.assertRaises(BlockingIOError):
                        with private_lease(bundle.parent, "candidate", create=False):
                            pass
                with private_lease(bundle.parent, "candidate", create=False):
                    pass
