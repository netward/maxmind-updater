from pathlib import Path
import hashlib
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rehearse_integrated_preparation as r
import test_fresh_active_refresh as fixtures
import test_module as module_fixtures


class IntegratedPreparationTests(unittest.TestCase):
    def fresh(self):
        f = fixtures.FreshActiveRefreshTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        m = module_fixtures.ModuleTests()
        m.setUp()
        self.addCleanup(m.doCleanups)
        for path in m.root.glob("current/*/*.csv"):
            shutil.copyfile(path, f.f.source / path.relative_to(m.root))
        sources = f.f.root / "module-sources"
        sources.mkdir(mode=0o700)
        for src, algorithm in ((m.geo, "sha256"), (m.ripe, "md5")):
            target = sources / src.name
            shutil.copyfile(src, target)
            target.with_name(target.name + ".checksum").write_text(
                hashlib.new(algorithm, target.read_bytes()).hexdigest() + "\n")
        return f, sources, m

    def execute(self, f, sources):
        def generate(base, config, directory):
            directory.mkdir(exist_ok=True)
        def build(base, config, generated, builder, **kwargs):
            f.f.fake_build(base, config, generated, f.f.converter, **kwargs)
        with patch("generate_asn_groups.generate", side_effect=generate), \
                patch("build_geoip_dat.build_geoip", side_effect=build):
            return r.rehearsal(f.f.config, f.f.source, f.evidence, f.f.root, sources,
                               builder=f.f.converter)

    def test_integrated_actual_render_and_fenced_commits(self):
        f, sources, m = self.fresh()
        result = self.execute(f, sources)
        self.assertEqual(result["new"], f.expected)
        self.assertEqual(result["new_module"], hashlib.sha256(m.render()).hexdigest())
        self.assertEqual(result["stale_rejected"], 2)
        self.assertEqual(result["geo_commit"]["generation"], 3)
        self.assertEqual(result["module_commit"]["generation"], 4)
        self.assertFalse(result["repeat_module"]["result"]["changed"])

    def test_corrupt_external_source_rejected(self):
        f, sources, _ = self.fresh()
        (sources / "dlc.dat").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Source checksum mismatch"):
            self.execute(f, sources)
        self.assertEqual(f.f.calls, 0)

    def test_tampered_sealed_module_rejected_before_commit(self):
        f, sources, _ = self.fresh()
        original = r.prepare_module
        def tamper(*args):
            seal = original(*args)
            path = r.life.isolated_root(args[0].config, args[0].store).parent / "prepared-module/module.txt"
            path.chmod(0o600)
            path.write_bytes(b"tampered")
            path.chmod(0o400)
            return seal
        with patch.object(r, "prepare_module", side_effect=tamper):
            with self.assertRaisesRegex(ValueError, "Prepared module bytes changed"):
                self.execute(f, sources)
        work, = f.f.root.glob("mmu-concurrent-build-*")
        self.assertFalse((work / "geobase/releases" / f.expected).exists())
