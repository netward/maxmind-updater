"""Real fork/flock/cache and handoff, synthetic generation boundary."""
import multiprocessing
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_concurrent_build as concurrent
import test_fresh_active_refresh as fixtures


class ConcurrentBuildTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.FreshActiveRefreshTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        return f

    def execute(self, f, *, corrupt=False):
        ctx = multiprocessing.get_context("fork")
        enter, generated = ctx.Event(), ctx.Event()
        actual = concurrent.life.fallback
        def generate(base, config, directory):
            if not enter.wait(10):
                raise RuntimeError("Test fallback did not start")
            start = time.process_time()
            while time.process_time() - start < 0.06:
                pass
            f.fake_generate(base, config, directory)
            generated.set()
        def fallback(*args):
            enter.set()
            if not generated.wait(10):
                raise RuntimeError("Test generation did not progress")
            return actual(*args)
        def build(*args, **kwargs):
            # Real cache checkpoints include converter-finished and after-cache.
            f.f.fake_build(*args, **kwargs)
            if corrupt:
                # A changed builder fingerprint cannot be recorded by cache.
                f.f.converter.write_bytes(b"changed")
        with patch("generate_asn_groups.generate", side_effect=generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build), \
                patch.object(concurrent.life, "fallback", side_effect=fallback):
            return concurrent.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root,
                                        builder=f.f.converter)

    def test_overlap_fence_and_verified_replan(self):
        f = self.fresh()
        result = self.execute(f)
        self.assertTrue(result["build"]["rebuilt"])
        self.assertGreater(result["build_overlap_seconds"], 0)
        self.assertGreater(result["builder_cpu_delta_seconds"], 0)
        self.assertTrue(result["stale_commit_rejected"])
        self.assertTrue(result["stale_files_unchanged"])
        self.assertEqual(result["fallback"]["generation"], 1)
        self.assertEqual(result["replanned_commit"]["generation"], 2)
        self.assertEqual(result["audit"]["active"], f.expected)
        self.assertFalse(result["cache_hit"]["rebuilt"])

    def test_changed_input_cannot_commit(self):
        f = self.fresh()
        before = concurrent.rb.output_snapshot(f.f.config, "geoip")
        with self.assertRaises((EOFError, ValueError)):
            self.execute(f, corrupt=True)
        self.assertEqual(concurrent.rb.output_snapshot(f.f.config, "geoip"), before)
        work, = f.f.root.glob("mmu-concurrent-build-*")
        self.assertEqual((work / "coordination/generation.json").is_file(), True)
        import json
        self.assertEqual(json.loads((work / "coordination/generation.json").read_text())["generation"], 1)

    def test_overlap_interval_math(self):
        self.assertEqual(concurrent.overlap_seconds(1, 5, 2, 6), 3)
        self.assertEqual(concurrent.overlap_seconds(1, 2, 3, 4), 0)
        self.assertEqual(concurrent.overlap_seconds(1, 9, 3, 4), 1)
