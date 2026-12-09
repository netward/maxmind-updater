"""SIGKILL and retry with synthetic converter but real independent publisher."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_build_crash as crash
import test_independent_build_cache as fixtures
from geobase_release import sha256


class IndependentBuildCrashTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.IndependentCacheTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        local = deepcopy(f.config)
        local["paths"]["output_geoip_path"] = str(f.workspace / "geobase/geoip.dat")
        return f, local

    def test_all_checkpoints(self):
        for point in crash.POINTS:
            with self.subTest(point=point):
                f, local = self.fresh()
                # Determine expected deterministic synthetic DAT from a
                # separate fixture, never from a partially published file.
                expected_fixture, _ = self.fresh()
                expected = expected_fixture.execute()["sha256"]
                result = crash.exercise(f.execute, f.workspace, local, expected, point)
                self.assertEqual(result["record_after_kill"], point == "after-cache")
                self.assertEqual(result["retry_rebuilt"], point != "after-cache")

    def test_generation_orphans_are_disposable_on_miss(self):
        f, local = self.fresh()
        generated = f.workspace / "generated"
        for name in (".text.mmu-old", ".asn-text-abcdefgh"):
            (generated / name).mkdir(parents=True)
            (generated / name / "partial").write_bytes(b"partial")
        result = f.execute()
        self.assertTrue(result["rebuilt"])
        self.assertFalse((generated / ".text.mmu-old").exists())
        self.assertFalse((generated / ".asn-text-abcdefgh").exists())

    def test_known_atomic_scratch_removed_but_unknown_file_kept(self):
        f, local = self.fresh()
        f.execute()
        root = f.workspace / "geobase"
        scratch = root / ".geoip.dat.abcdefgh"
        scratch.write_bytes(b"partial")
        unrelated = root / "operator-note"
        unrelated.write_bytes(b"keep")
        self.assertFalse(f.execute()["rebuilt"])
        self.assertFalse(scratch.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_hardlink_rejected_without_touching_source(self):
        f, local = self.fresh()
        source = f.converter
        before = source.read_bytes()
        (f.workspace / "link").hardlink_to(source)
        with self.assertRaisesRegex(ValueError, "Unsafe baseline workspace"):
            f.execute()
        self.assertEqual(source.read_bytes(), before)

    def test_corrupt_immutable_report_not_certified_on_retry(self):
        f, local = self.fresh()
        result = f.execute()
        report = f.workspace / "geobase/releases" / result["sha256"] / "report.json"
        report.write_text('{"google":{"cidr_count":99}}')
        with self.assertRaisesRegex(ValueError, "metadata or report differs"):
            f.execute()
        self.assertFalse((f.workspace / crash.STATE).exists())
        self.assertEqual(report.read_text(), '{"google":{"cidr_count":99}}')

    def test_invalidated_old_success_not_reused(self):
        f, local = self.fresh()
        original = f.execute()
        release = f.workspace / "geobase/releases" / original["sha256"] / "geoip.dat"
        f.converter.write_bytes(b"changed input")
        crash.kill_at(f.execute, "invalidated")
        self.assertFalse((f.workspace / crash.STATE).exists())
        self.assertTrue(f.execute()["rebuilt"])
        self.assertEqual(sha256(release), original["sha256"])
        self.assertFalse(f.execute()["rebuilt"])


if __name__ == "__main__":
    unittest.main()
