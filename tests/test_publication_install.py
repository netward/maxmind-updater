"""Install real code in a temporary prefix. No external writes or package commands."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
import test_publication_writer as fixtures


class InstalledWriterTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.WriterTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        self.prefix = f.base / 'installed'
        self.lock = f.base / 'updater.lock'
        self.lock.touch(mode=0o600)
        script = (ROOT / 'deploy/install-server.sh').read_text()
        # Exercise the actual install arrays and all application install commands.
        setup = script[script.index('publication_runtime=('):script.index('# Do not replace code')]
        copy = script[script.index("echo '[2/5]"):script.index("echo '[4/5]")]
        env = dict(PATH='/usr/bin:/bin', REPO_ROOT=str(ROOT), SCRIPT_DIR=str(ROOT / 'deploy'),
                   SOURCE=str(ROOT / 'server'), DEST=str(self.prefix))
        subprocess.run(['bash', '-euc', setup + copy], env=env, check=True, capture_output=True)
        for rel in ('publication_writer.py', 'release_retention.py', 'bin/update-all.sh'):
            p = self.prefix / rel
            p.write_text(p.read_text().replace('/opt/maxmind-updater', str(self.prefix))
                         .replace('/run/lock/maxmind-updater.lock', str(self.lock)))
        (self.prefix / 'config.yaml').write_text(json.dumps(f.config))
        for filename in ('downloader.py', 'verify.py', 'extract.py'):
            (self.prefix / filename).write_text('#!/bin/bash\nexit 39\n')
        # An exit here proves successful enrollment checks ran before input acquisition.
        (self.prefix / 'disk_guard.py').write_text((ROOT / 'server/disk_guard.py').read_text()
                                                   .replace('/opt/maxmind-updater', str(self.prefix)))

    def invoke(self, contents):
        (self.prefix / '.env').write_text(contents)
        return subprocess.run(['bash', str(self.prefix / 'bin/update-all.sh')], cwd=self.f.base,
                              env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True, timeout=30)

    def test_isolated_imports_and_pinned_preflight(self):
        for name in ('publication_writer.py', 'publication_migration.py',
                     'publication_emergency.py', 'publication_maintenance.py'):
            cmd = ['/usr/bin/python3', '-I', '-B', str(self.prefix / name), '--help']
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            self.assertEqual(r.returncode, 0, r.stderr)
        f = self.f
        env = (f'MMU_GEODB_SEPARATE_STAGE=true\nMMU_PUBLICATION_MODE=maxmind\n'
               f'MMU_PUBLICATION_ROOT="{f.destination}"\nMMU_PUBLICATION_EXPORT="{f.edge}"\n'
               f'MMU_PUBLICATION_PLAN_SHA256={f.pin}\n')
        self.assertNotEqual(self.invoke(env.replace(f.pin, "0"*64)).returncode, 39)
        result = self.invoke(env)
        self.assertEqual(result.returncode, 39, result.stderr)
        self.assertIn('"generation": 1', result.stdout)
        self.assertFalse(f.edge.exists())

    def test_disabled_default_and_partial_config(self):
        self.assertEqual(self.invoke('').returncode, 39)
        for contents in ('MMU_PUBLICATION_ROOT=/invalid', 'MMU_PUBLICATION_MODE=candidate',
                         'MMU_PUBLICATION_MODE=auto', 'MMU_PUBLICATION_MODE=maxmind',
                         'MMU_PUBLICATION_MODE='):
            with self.subTest(contents=contents):
                self.assertIn(self.invoke(contents).returncode, (1, 2))

    def test_removal_list_covers_all_installed_writer_dependencies(self):
        files = [p.relative_to(self.prefix) for p in (self.prefix / 'publication-runtime').iterdir()]
        self.assertGreater(len(files), 10)
        remove = (ROOT / 'deploy/server.sh').read_text()
        for name in ('publication_emergency.py', 'publication_maintenance.py'):
            self.assertIn(f"'{name}'", remove)
            self.assertEqual((self.prefix / name).read_bytes(), (ROOT / 'server' / name).read_bytes())
        for path in files:
            self.assertIn(f"'{path}'", remove)
            self.assertEqual((self.prefix / path).read_bytes(), (ROOT / 'scripts' / path.name).read_bytes())
