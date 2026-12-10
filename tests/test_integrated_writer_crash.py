"""Crash tests use the real isolated transaction machinery, synthetic DAT input."""
import signal
import unittest
from unittest.mock import patch

import test_integrated_preparation as fixtures
import rehearse_integrated_writer_crash as r


class IntegratedWriterCrashTests(unittest.TestCase):
    def execute(self, point, *, emergency=False):
        helper = fixtures.IntegratedPreparationTests()
        self.addCleanup(helper.doCleanups)
        f, sources, _ = helper.fresh()

        def generate(base, config, directory):
            directory.mkdir(exist_ok=True)

        def build(base, config, generated, builder, **kwargs):
            f.f.fake_build(base, config, generated, f.f.converter, **kwargs)

        with patch("generate_asn_groups.generate", side_effect=generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build):
            result = r.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root,
                                 sources, builder=f.f.converter, crash_point=point,
                                 emergency=emergency)
        self.assertEqual(result["sigkill_exitcode"], -signal.SIGKILL)
        self.assertEqual(result["new"], f.expected)
        for key in ("cache_unchanged", "sealed_module_unchanged",
                    "source_unchanged", "evidence_unchanged", "module_sources_unchanged"):
            self.assertTrue(result[key], key)
        self.assertFalse(result["production_integration"])
        if not emergency:
            self.assertEqual(result["resumed_from"], point)
            self.assertEqual(result["generation"], 4)
            self.assertTrue(result["intent_clear"])
            self.assertFalse(result["rebuild_invoked"])
            self.assertFalse(result["module_render_invoked"])
            self.assertEqual(result["audit"]["active"], f.expected)
            self.assertEqual(result["audit"]["pin"], f.expected)
            self.assertEqual(result["audit"]["module"], result["new_module"])
        return result

    def test_kill_before_geo_commit(self):
        result = self.execute("before-geo")
        self.assertEqual(result["generation_after_crash"], 2)
        self.assertEqual(result["geo_after_crash"], result["old"])
        self.assertEqual(result["module_after_crash"], result["old_module"])

    def test_kill_between_geo_and_module_commit(self):
        result = self.execute("after-geo")
        self.assertEqual(result["generation_after_crash"], 3)
        self.assertEqual(result["geo_after_crash"], result["new"])
        self.assertEqual(result["module_after_crash"], result["old_module"])

    def test_kill_after_module_commit_before_intent_cleanup(self):
        result = self.execute("after-module")
        self.assertEqual(result["generation_after_crash"], 4)
        self.assertEqual(result["geo_after_crash"], result["new"])
        self.assertEqual(result["module_after_crash"], result["new_module"])

    def test_emergency_invalidates_interrupted_cycle(self):
        result = self.execute("after-geo", emergency=True)
        self.assertTrue(result["stale_rejected"])
        self.assertFalse(result["intent_clear"])
        self.assertEqual(result["emergency"]["generation"], 4)
        self.assertFalse(result["emergency"]["fallback"]["decision"]["changed"])
