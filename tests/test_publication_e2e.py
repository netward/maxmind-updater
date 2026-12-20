import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import accept_publication_e2e as e2e


class PublicationE2ETests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        pair = 'snapshots/' + 'a' * 64
        self.flat = self.root / pair
        self.flat.mkdir(parents=True)
        self.geo = self.publish('geoip', 'geoip.dat', b'DAT fixture')
        self.mod = self.publish('module', 'module.txt', b'#!name=module\n')
        (self.flat / 'version.json').write_text(json.dumps({'file': 'geoip.dat', 'sha256': self.geo}))
        digest = e2e.digest((self.flat / 'latest.json').read_bytes() + (self.flat / 'module-latest.json').read_bytes())
        self.flat = self.flat.rename(self.flat.parent / digest)
        (self.root / 'current').symlink_to('snapshots/' + digest)

    def publish(self, kind, name, data):
        pin = e2e.digest(data)
        prefix = '' if kind == 'geoip' else 'module-'
        relative = f'{prefix}releases/{pin}/{name}'
        manifest = {'schema_version': 1, 'sha256': pin, 'version': pin, 'size_bytes': len(data),
                    'files': {kind: relative, 'sha256': relative + '.sha256'}}
        (self.flat / (prefix + 'latest.json')).write_text(json.dumps(manifest))
        for output in (self.flat / name, self.root / relative):
            output.parent.mkdir(exist_ok=True, parents=True)
            output.write_bytes(data)
            output.with_name(name + '.sha256').write_text(pin + '\n')
        return pin

    def test_https_real_client_cli(self):
        import test_publication_export
        fixture = test_publication_export.ExportTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        receipt = fixture.publish(fixture.first)
        command = [sys.executable, '-I', '-B', str(ROOT / 'scripts/accept_publication_e2e.py'),
                   '--root', receipt['destination'], '--geoip-sha256', receipt['geoip_sha256'],
                   '--module-sha256', receipt['module_sha256']]
        proc = subprocess.run(command, env={'PATH': '/usr/bin:/bin', 'MMU_CONFIG_FILE': '/bad',
                              'HTTPS_PROXY': 'https://127.0.0.1:1'}, text=True,
                              capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['destinations_verified'], 3)
        self.assertEqual(result['corrupt_inputs_rejected'], 3)
        for key in ('rollback_verified', 'noop_verified', 'legacy_repair_verified'):
            self.assertTrue(result[key])
        self.assertFalse(result['origin_verified'])
        self.assertFalse(result['live_client_updated'])

    def test_bad_expected_digest_or_sidecar(self):
        with self.assertRaisesRegex(ValueError, 'pin'):
            e2e.run(self.root, '../invalid', self.mod)
        (self.flat / 'module.txt.sha256').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            e2e.run(self.root, self.geo, self.mod)

    def test_current_rejects_noncanonical_target(self):
        current = self.root / 'current'
        current.unlink()
        current.symlink_to(self.flat)
        with self.assertRaisesRegex(ValueError, 'pointer'):
            e2e.run(self.root, self.geo, self.mod)

    def test_refuse_payload_alias(self):
        path = self.flat / 'geoip.dat'
        path.unlink()
        path.symlink_to(self.root / f'releases/{self.geo}/geoip.dat')
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            e2e.run(self.root, self.geo, self.mod)

    def test_wrong_flat_bytes(self):
        (self.flat / 'module.txt').write_bytes(b'unapproved')
        with self.assertRaisesRegex(ValueError, 'payload'):
            e2e.run(self.root, self.geo, self.mod)

    def test_no_origin_downgrade_credentials_or_redirect(self):
        with patch.object(e2e, 'HTTPSConnection') as connect:
            for origin in ('http://example.test', 'https://user:pass@example.test', 'https://test/../'):
                with self.assertRaisesRegex(ValueError, 'HTTPS'):
                    e2e.verify_origin(origin, {}, 'Basic test')
            connect.assert_not_called()
            connect.return_value.getresponse.return_value.status = 302
            with self.assertRaisesRegex(ValueError, 'Origin mismatch'):
                e2e.verify_origin('https://example.test', {'/latest.json': b'{}'}, 'Basic test')
            connect.return_value.request.assert_called_once()

    def test_explicit_origin_uses_exact_files(self):
        files = e2e.routes(self.root, self.geo, self.mod)
        with tempfile.TemporaryDirectory() as name, e2e.loopback(
                Path(name), files, 'ephemeral') as (url, cert, seen):
            context = e2e.ssl.create_default_context(cafile=str(cert))
            e2e.verify_origin(url, files, None, context=context)
            e2e.verify_origin(url, files, e2e.basic('probe', 'ephemeral'), context=context)
            self.assertEqual(set(seen), set(files))
            with self.assertRaisesRegex(ValueError, 'Origin mismatch'):
                e2e.verify_origin(url, dict(files, **{'/geoip.dat': b'wrong'}),
                                  e2e.basic('probe', 'ephemeral'), context=context)


if __name__ == '__main__':
    unittest.main()
