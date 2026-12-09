"""Consolidated orchestration tests; synthetic fixtures, no provider promotion."""
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import isolated_publication_lifecycle as life
import rehearse_retention_crash as deletion
import test_pin_rotation as fixtures
import test_independent_build_cache as cache_fixtures

r, journal = life.retention, life.journal


class ConsolidatedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PinRotationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def refresh(self, eligible=True, *, rebuilt=True):
        f = self.f
        # Existing synthetic independent DAT is supplied by PinRotationTests.
        # Real fingerprint verification has separate test below; host uses
        # real builder and actual record without these mocks.
        with patch.object(life, "run_independent_geoip", return_value={"rebuilt": rebuilt, "sha256": f.new}) as build, \
                patch.object(life, "verify_cache", return_value=f.new):
            result = life.refresh(f.config, f.store, f.surrogate, f.source,
                                  f.source_config, eligible=eligible)
            self.assertEqual(build.call_count, 1)
            return result

    def test_startup_rollback_refresh_rotate_and_hit(self):
        f = self.f
        journal.kill_at(f.config, f.pin["sha256"], "version.json")
        first = self.refresh()
        self.assertEqual(first["startup"]["journal"]["action"], "rollback")
        self.assertTrue(first["rotation"]["changed"])
        self.assertFalse(first["decision"]["changed"])
        second = self.refresh(rebuilt=False)
        self.assertIsNone(second["rotation"])
        self.assertFalse(second["build"]["rebuilt"])
        self.assertEqual(second["decision"]["to"], f.other)

    def test_fallback_has_no_builder_or_new_pruning(self):
        f = self.f
        f.rotate()
        with patch.object(life, "run_independent_geoip", side_effect=AssertionError("build")), \
                patch.object(r, "run", side_effect=AssertionError("prune")):
            result = life.fallback(f.config, f.store, f.surrogate)
        self.assertEqual(result["decision"]["to"], f.new)
        self.assertFalse(result["build_invoked"])
        self.assertFalse(result["new_prune_invoked"])

    def test_ineligible_surrogate_requires_fallback_before_refresh(self):
        f = self.f
        with patch.object(life, "run_independent_geoip") as build:
            with self.assertRaisesRegex(ValueError, "Fallback required"):
                life.refresh(f.config, f.store, f.surrogate, f.source, f.source_config)
            build.assert_not_called()

    def test_active_maxmind_new_digest_uses_durable_handoff(self):
        f = self.f
        life.fallback(f.config, f.store, f.surrogate)
        result = self.refresh(eligible=False)
        self.assertTrue(result["rotation"]["changed"])
        self.assertEqual(result["rotation"]["new"], f.new)
        self.assertEqual(result["decision"]["to"], f.new)
        self.assertFalse(result["decision"]["changed"])
        self.assertEqual(life.baseline.inspect(f.config, f.store)["sha256"], f.new)
        self.assertEqual(life.rb.output_snapshot(f.config, "geoip")["geoip.dat"], f.new)

    def test_conflicting_lifecycle_transactions_fail_before_recovery(self):
        f = self.f
        journal.kill_at(f.config, f.pin["sha256"], "intent")
        (f.root / r.PREP).write_bytes(b"partial")
        before = fixtures.fixtures.fixture.files(f.root)
        with self.assertRaisesRegex(ValueError, "Conflicting lifecycle"):
            life.startup(f.config, f.store)
        self.assertEqual(fixtures.fixtures.fixture.files(f.root), before)

    def test_recover_deletion_without_new_policy_pass_even_disabled(self):
        f = self.f
        f.rotate()
        f.config["retention"] = {"enabled": True, "keep_last": 1, "min_age_hours": 48}
        now = max(p.stat().st_mtime_ns for p in (f.root / "releases").iterdir()) + deletion.HOUR
        os.utime(f.root / "releases" / f.other, ns=(now, now))
        r.run(f.config, now_ns=now, transactional=True, protect_baseline=True)
        deletion.kill_at(f.config, now + 49*deletion.HOUR, "delete-partial")
        f.config["retention"]["enabled"] = False
        with patch.object(r, "run", side_effect=AssertionError("new prune")):
            result = life.fallback(f.config, f.store, f.surrogate)
        self.assertEqual(result["startup"]["deletion_recovered"], 1)
        self.assertEqual(result["decision"]["to"], f.new)
        self.assertFalse((f.root / "releases" / f.pin["sha256"]).exists())
        r.assert_no_deletion(f.root)

    def test_cache_fingerprint_verified_and_changed_input_rejected(self):
        f = cache_fixtures.IndependentCacheTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        built = f.execute()
        self.assertEqual(life.verify_cache(f.source, f.config, f.workspace,
                                          builder=f.converter), built["sha256"])
        f.converter.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "not verified"):
            life.verify_cache(f.source, f.config, f.workspace, builder=f.converter)

    def test_source_overlap_denied(self):
        f = self.f
        with patch.object(life, "run_independent_geoip") as build:
            with self.assertRaisesRegex(ValueError, "separate publication"):
                life.refresh(f.config, f.store, f.surrogate, f.source, f.config,
                             eligible=True)
            build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
