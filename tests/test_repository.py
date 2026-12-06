import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class RepositoryLayoutTests(unittest.TestCase):
    def test_required_files_exist(self):
        paths = [
            'server/downloader.py', 'server/verify.py', 'server/extract.py',
            'server/generate_asn_groups.py', 'server/build_geoip_dat.py',
            'server/config.yaml', 'server/bin/update-all.sh',
            'server/release_retention.py', 'docs/release-retention.md',
            'server/build_cache.py', 'docs/build-cache.md',
            'server/disk_guard.py', 'docs/disk-guard.md',
            'server/rollback_release.py', 'docs/rollback-release.md',
            'client/resolve_manifest.py', 'docs/manifest-rollout.md',
            'server/.env.example', 'client/pull-geobase.sh',
            'client/.env.example', 'deploy/install-server.sh',
            'deploy/install-client.sh', 'deploy/server.sh', 'deploy/client.sh',
            'docs/management.md',
            'deploy/systemd/maxmind-updater.service',
            'deploy/systemd/maxmind-updater.timer',
            'deploy/systemd/mmu-client.service',
            'deploy/systemd/mmu-client.timer',
        ]
        for p in paths:
            with self.subTest(path=p):
                self.assertTrue((ROOT / p).is_file())

    def test_no_real_secrets_or_generated_data(self):
        banned = ['server/.env', 'client/.env', 'server/geobase/geoip.dat',
                  'server/downloads/GeoLite2-ASN-CSV.zip']
        for p in banned:
            with self.subTest(path=p):
                self.assertFalse((ROOT / p).exists())

    def test_systemd_names_and_paths(self):
        for name, expected_exec in [
            ('maxmind-updater', '/opt/maxmind-updater/bin/update-all.sh'),
            ('mmu-client', '/opt/mmu-client/pull-geobase.sh'),
        ]:
            content = (ROOT / f'deploy/systemd/{name}.service').read_text()
            self.assertIn(f'ExecStart={expected_exec}', content)
            timer = (ROOT / f'deploy/systemd/{name}.timer').read_text()
            self.assertIn('Persistent=true', timer)

    def test_example_env_variables(self):
        server = (ROOT / 'server/.env.example').read_text()
        client = (ROOT / 'client/.env.example').read_text()
        for name in ('MAXMIND_ACCOUNT_ID', 'MAXMIND_LICENSE_KEY'):
            self.assertIn(name, server)
        for name in ('GEODATA_URL', 'GEODATA_USER', 'GEODATA_PASS',
                     'XRAY_GEOIP_PATH', 'HYSTERIA_GEOIP_PATH'):
            self.assertIn(name, client)


if __name__ == '__main__':
    unittest.main()
