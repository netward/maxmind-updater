"""Build only from a throwaway Git repository with no access to host services."""
from pathlib import Path
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import release_package as pkg


class PackageTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, text=True,
                                       env={'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1',
                                            'GIT_CONFIG_GLOBAL': '/dev/null'}).strip()

    def commit(self):
        self.git('add', '-f', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'Fixture')
        return self.git('rev-parse', 'HEAD')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base/'repo'
        self.repo.mkdir()
        self.git('init', '-q', '--object-format=sha1')
        for path in (*pkg.FILES, 'server/.env', 'server/geobase/geoip.dat'):
            target = self.repo/path
            target.parent.mkdir(parents=True, exist_ok=True)
            if path in pkg.FILES:
                shutil.copyfile(ROOT/path, target)
            else:
                target.write_bytes(b'LOCAL ONLY')
        self.head = self.commit()
        self.archive = self.base/'out.tar'

    def test_exact_commit_independent_of_dirty_tree_and_later_commits(self):
        first = pkg.build(self.repo, self.head, self.archive)
        (self.repo/'server/config.yaml').write_bytes(b'LOCAL ONLY')
        self.assertEqual(pkg.verify(self.repo, self.head, self.archive, first['sha256']), first)
        later = self.commit()
        with self.assertRaises(ValueError):
            pkg.verify(self.repo, later, self.archive, first['sha256'])
        second = pkg.build(self.repo, self.head, self.base/'rebuild.tar')
        self.assertEqual(first, second)
        self.assertEqual(self.archive.read_bytes(), (self.base/'rebuild.tar').read_bytes())
        self.assertNotIn(b'LOCAL ONLY', self.archive.read_bytes())
        self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            pkg.build(self.repo, self.head, self.archive)

    def test_reject_modified_tar_even_if_supplied_hash_updated(self):
        report = pkg.build(self.repo, self.head, self.archive)
        with self.assertRaises(ValueError):
            pkg.verify(self.repo, self.head, self.archive, '0'*64)
        with self.assertRaises(ValueError):
            pkg.verify(self.repo, self.head, self.archive, report['sha256'][:8])
        original = self.archive.read_bytes()
        for bad in (original + b'junk', original[:-512], original[:1024]+b'!'+original[1025:]):
            self.archive.write_bytes(bad)
            with self.assertRaises(ValueError):
                pkg.verify(self.repo, self.head, self.archive, pkg.digest(bad))
        self.archive.write_bytes(original)
        link = self.base/'linked.tar'
        link.symlink_to(self.archive)
        with self.assertRaises(ValueError):
            pkg.verify(self.repo, self.head, link, report['sha256'])

    def test_reject_refs_missing_and_symlinked_payload(self):
        for ref in ('HEAD', 'main', self.head[:12], '--help', self.head+'^'):
            with self.assertRaises(ValueError):
                pkg.build(self.repo, ref, self.archive)
        script = self.repo/'server/publication_writer.py'
        script.unlink()
        with self.assertRaises(ValueError):
            pkg.build(self.repo, self.commit(), self.archive)
        script.symlink_to('.env')
        with self.assertRaises(ValueError):
            pkg.build(self.repo, self.commit(), self.archive)
        self.assertFalse(self.archive.exists())

    def test_package_manifest_and_install_without_repository(self):
        package = pkg.build(self.repo, self.head, self.archive)
        base = self.base/'dist'
        # Only write freshly generated, verified entries from the fixed list.
        with tarfile.open(fileobj=io.BytesIO(self.archive.read_bytes()), mode='r:') as tar:
            self.assertEqual(tar.getnames(), ['MANIFEST.json', *pkg.FILES])
            manifest = json.load(tar.extractfile('MANIFEST.json'))
            self.assertEqual(manifest['revision'], self.head)
            self.assertEqual(len(manifest['files']), package['file_count'])
            for member in tar:
                self.assertTrue(member.isfile())
                self.assertEqual((member.uid, member.gid, member.mtime), (0, 0, 0))
                if member.name == 'MANIFEST.json':
                    continue
                path = base/member.name
                path.parent.mkdir(parents=True, exist_ok=True)
                payload = tar.extractfile(member).read()
                self.assertEqual(manifest['files'][member.name],
                                 dict(sha256=pkg.digest(payload), size=len(payload)))
                path.write_bytes(payload)
        for side in ('server', 'client'):
            target = self.base/side
            script = (base/'deploy'/('install-'+side+'.sh')).read_text()
            if side == 'server':
                setup = script[script.index('publication_runtime=('):script.index('# Do not replace code')]
                copy = script[script.index("echo '[2/5]"):script.index("echo '[4/5]")]
            else:
                setup = ''
                copy = script[script.index("echo '[2/4]"):script.index("echo '[3/4]")]
            env = dict(PATH='/usr/bin:/bin', REPO_ROOT=str(base), SCRIPT_DIR=str(base/'deploy'),
                       SOURCE=str(base/side), DEST=str(target))
            subprocess.run(['bash', '-euc', setup+copy], check=True, env=env, capture_output=True)
            self.assertEqual(stat.S_IMODE((target/'.env').stat().st_mode), 0o600)
        for name in ('writer', 'emergency', 'maintenance'):
            subprocess.run(['/usr/bin/python3', '-I', '-B', str(self.base/'server'/f'publication_{name}.py'),
                            '--help'], check=True, capture_output=True, timeout=15)
        self.assertTrue(os.access(self.base/'client/pull-geobase.sh', os.X_OK))
