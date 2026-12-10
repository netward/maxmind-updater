"""Durable public release holds, including actual deletion and writer death."""
from copy import deepcopy
from pathlib import Path
import os
import time
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_release_leases as r
import test_pin_rotation as fixtures

leases = r.leases


class ReleaseLeaseTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.PinRotationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        r.life.mode.apply(f.config, f.store, f.surrogate, "maxmind")
        return f

    def test_full_lifecycle(self):
        f = self.fresh()
        result = r.exercise(f.config, f.store, f.surrogate, f.source_config,
                            f.workspace, f.new, "leases")
        self.assertEqual(result["unleased_deleted"], 1)
        self.assertEqual(result["released_deleted"], 2)
        self.assertTrue(result["registry_empty"])

    def test_corrupt_registry_prevents_retention(self):
        f = self.fresh()
        locks = r.rehearsal.setup(f.config, f.store)
        r.mutate(locks, lambda: leases.acquire(f.root, "reader", "releases", f.other))
        (locks.directory / leases.NAME).write_text('{"schema_version":1,"leases":{"bad":{}}}')
        retained = deepcopy(f.config)
        retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        before = r.crash.evidence_tools.snapshot_files(f.root)
        with self.assertRaisesRegex(ValueError, "Invalid release lease record"):
            r.mutate(locks, lambda: r.life.retention.run(retained, protect_baseline=True,
                                                       transactional=True))
        self.assertEqual(r.crash.evidence_tools.snapshot_files(f.root), before)

    def test_identity_and_authority(self):
        f = self.fresh()
        locks = r.rehearsal.setup(f.config, f.store)
        with self.assertRaisesRegex(ValueError, "authority required"):
            leases.acquire(f.root, "reader", "releases", f.other)
        r.mutate(locks, lambda: leases.acquire(f.root, "reader", "releases", f.other))
        with self.assertRaisesRegex(ValueError, "already bound"):
            r.mutate(locks, lambda: leases.acquire(f.root, "reader", "releases", f.pin["sha256"]))
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            r.mutate(locks, lambda: leases.release(f.root, "reader", "releases", f.pin["sha256"]))
        with self.assertRaisesRegex(ValueError, "Invalid leased release identity"):
            r.mutate(locks, lambda: leases.acquire(f.root, "private", "candidate", f.other))
        self.assertEqual(leases.protected_sets(f.root)["releases"], {f.other})

    def test_corrupt_leased_release_prevents_retention(self):
        f = self.fresh()
        locks = r.rehearsal.setup(f.config, f.store)
        r.mutate(locks, lambda: leases.acquire(f.root, "reader", "releases", f.other))
        (f.root / "releases" / f.other / "report.json").write_text("{}")
        retained = deepcopy(f.config)
        retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        before = r.crash.evidence_tools.snapshot_files(f.root)
        with self.assertRaisesRegex(ValueError, "Leased release hash mismatch"):
            r.mutate(locks, lambda: r.life.retention.run(retained, protect_baseline=True,
                                                       transactional=True))
        self.assertEqual(r.crash.evidence_tools.snapshot_files(f.root), before)

    def test_grace_restarts_without_intermediate_retention(self):
        f = self.fresh()
        now = time.time_ns()
        old = f.root / "releases" / f.other
        os.utime(old, ns=(now - 100 * r.HOUR, now - 100 * r.HOUR))
        active = f.root / "releases" / f.pin["sha256"]
        os.utime(active, ns=(now, now))
        locks = r.rehearsal.setup(f.config, f.store)
        retained = deepcopy(f.config)
        retained["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        def prune(at):
            return r.mutate(locks, lambda: r.life.retention.run(
                retained, now_ns=at, protect_baseline=True, transactional=True))
        self.assertEqual(prune(now), 0)
        self.assertIn("releases/" + f.other, r.life.retention.read_state(
            f.root / r.life.retention.STATE_NAME))
        r.mutate(locks, lambda: leases.acquire(f.root, "reader", "releases", f.other))
        r.mutate(locks, lambda: leases.release(f.root, "reader", "releases", f.other))
        self.assertEqual(prune(now + 49 * r.HOUR), 0)
        self.assertTrue(old.is_dir())
        self.assertEqual(prune(now + 98 * r.HOUR), 1)
        self.assertFalse(old.exists())
