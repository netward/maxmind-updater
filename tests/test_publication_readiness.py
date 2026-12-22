import fcntl
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import verify_publication_readiness as probe


class PublicationReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dat, self.mod, self.lock = (self.root / p for p in ('geoip.dat', 'module.txt', 'mmu.lock'))
        self.lock.touch(mode=0o600)
        self.dat.write_bytes(b'geo')
        self.mod.write_bytes(b'module')
        for path in (self.dat, self.mod):
            path.chmod(0o644)
        self.common = ['--revision', 'a' * 40, '--session', 'b' * 64, '--geoip-sha256',
                       probe.e2e.digest(b'geo'), '--module-sha256', probe.e2e.digest(b'module')]
        self.endpoint = ['--origin', 'https://example.test/data']
        self.targets = ['--client-host', socket.gethostname(), '--lock', str(self.lock),
                        '--xray-path', str(self.dat), '--xray-service', 'xray.service',
                        '--hysteria-path', str(self.dat), '--hysteria-service', 'hysteria@1.service',
                        '--module-path', str(self.mod)]
        self.service_id = {'pid': 125, 'invocation_id': 'a' * 32}
        self.client = self.root / 'client.json'
        self.origin = self.root / 'origin.json'

    def collect_client(self):
        args = probe.arguments(['client', *self.common, *self.targets])
        with patch.object(probe, 'checkout'), patch.object(probe, 'service', return_value=self.service_id):
            report = probe.run(args)
        self.client.write_bytes(probe.encode(report))
        self.client.chmod(0o600)
        return report

    def collect(self):
        self.collect_client()
        args = probe.arguments(['origin', *self.common, *self.endpoint, '--root', str(self.root)])
        with patch.object(probe, 'checkout'), patch.object(probe.e2e, 'run',
                return_value=probe.origin_observation(args)['probe']) as origin:
            report = probe.run(args)
            origin.assert_called_once_with(self.root, self.common[5], self.common[7], origin=self.endpoint[1])
        self.origin.write_bytes(probe.encode(report))
        self.origin.chmod(0o600)

    def verify_args(self):
        argv = ['verify', *self.common, *self.endpoint, *self.targets]
        for role, file in [('origin', self.origin), ('client', self.client)]:
            argv += ['--' + role + '-report', str(file), '--' + role + '-sha256',
                     probe.e2e.digest(file.read_bytes())]
        return argv

    def test_verify_cli_offline_shared_dat_and_module(self):
        self.collect()
        self.dat.unlink()
        self.mod.unlink()
        self.lock.unlink()
        result = subprocess.run([sys.executable, '-I', '-B', str(Path(probe.__file__)), *self.verify_args()],
                                capture_output=True, check=True, timeout=10)
        value = json.loads(result.stdout)
        self.assertEqual(value['scope'], 'publication-readiness-review')
        self.assertFalse(value['activation_authorized'])
        self.assertFalse(value['promotion_authorized'])
        self.assertTrue(value['observation']['installed_module_verified'])
        self.assertFalse(value['observation']['daemon_payload_verified'])
        self.assertEqual(len(value['observation']['running_services']), 2)

    def test_one_role_no_module_is_explicit(self):
        self.targets = self.targets[:8]
        self.collect()
        value = probe.run(probe.arguments(self.verify_args()))
        self.assertFalse(value['observation']['installed_module_verified'])
        self.assertEqual(list(value['observation']['selection']['targets']), ['xray'])

    def test_missing_busy_and_replaced_lock_no_creation(self):
        with self.lock.open() as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.collect_client()
        self.lock.unlink()
        with self.assertRaises(FileNotFoundError):
            self.collect_client()
        self.assertFalse(self.lock.exists())
        self.lock.touch(mode=0o600)
        self.check_replaced(self.lock)

    def check_replaced(self, path):
        def switch(unit):
            path.rename(self.root / 'moved')
            path.write_bytes((self.root / 'moved').read_bytes())
            return self.service_id
        args = probe.arguments(['client', *self.common, *self.targets[:8]])
        with patch.object(probe, 'checkout'), patch.object(probe, 'service', side_effect=switch):
            with self.assertRaisesRegex(ValueError, 'changed'):
                probe.run(args)

    def test_same_bytes_renamed_under_reader(self):
        self.check_replaced(self.dat)

    def test_wrong_installed_pair_and_separate_hysteria(self):
        second = self.root / 'second.dat'
        self.targets[9] = str(second)
        second.write_bytes(b'other')
        second.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.collect_client()
        second.write_bytes(b'geo')
        self.collect_client()
        self.mod.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.collect_client()

    def test_transaction_scratch_or_unsafe_alias(self):
        scratch = self.root / 'module.txt.mmu-restore.12345678'
        scratch.touch()
        with self.assertRaisesRegex(ValueError, 'scratch'):
            self.collect_client()
        scratch.unlink()
        scratch.hardlink_to(self.mod)
        with self.assertRaises(ValueError):
            self.collect_client()
        self.mod.unlink()
        self.mod.symlink_to(scratch)
        with self.assertRaisesRegex(ValueError, 'Noncanonical'):
            self.collect_client()

    def test_wrong_host_path_unit_and_pair(self):
        for index, value in [(1, 'other.invalid'), (5, '/root/.env'), (7, 'bad*.service'),
                             (11, 'xray.service'), (13, '/wrong.txt')]:
            with self.subTest(value=value), patch.object(self, 'targets', self.targets.copy()):
                self.targets[index] = value
                with self.assertRaises(ValueError):
                    self.collect_client()

    def test_service_restart_fails(self):
        args = probe.arguments(['client', *self.common, *self.targets[:8]])
        with patch.object(probe, 'checkout'), patch.object(probe, 'service', side_effect=[
                self.service_id, dict(self.service_id, pid=999)]):
            with self.assertRaisesRegex(ValueError, 'Service changed'):
                probe.run(args)

    def test_service_must_be_running(self):
        report = ('ActiveState=active\nSubState=running\nLoadState=loaded\nMainPID=125\n'
                  'Id=xray.service\nInvocationID=' + 'a' * 32 + '\n')
        with patch.object(probe.subprocess, 'run') as command:
            command.return_value.stdout = report
            self.assertEqual(probe.service('xray.service'), self.service_id)
            self.assertEqual(command.call_args.args[0][-2:], ['--', 'xray.service'])
            self.assertEqual(command.call_args.kwargs['env'], probe.ENV)
            command.return_value.stdout = report.replace('running', 'exited')
            with self.assertRaises(ValueError):
                probe.service('xray.service')

    def test_reject_replay_bad_pair_or_changed_selected_roles(self):
        self.collect()
        for attr, value in [('revision', 'b' * 40), ('session', 'a' * 64), ('client_host', 'wrong'),
                            ('origin', 'https://other.invalid'), ('geoip_sha256', 'f' * 64),
                            ('module_sha256', 'c' * 64), ('origin_sha256', '0' * 64),
                            ('client_sha256', 'd' * 64), ('module_path', None)]:
            args = probe.arguments(self.verify_args())
            setattr(args, attr, value)
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                probe.run(args)
        first = json.loads(self.client.read_bytes())['started_ns']
        for moment in (first - 1, first + probe.WINDOW_NS + 1):
            with patch.object(probe.time, 'time_ns', return_value=moment), self.assertRaises(ValueError):
                probe.run(probe.arguments(self.verify_args()))

    def test_incomplete_or_duplicate_reports_even_when_repinned(self):
        self.collect()
        valid = self.origin.read_bytes()
        for bad in [valid.replace(b'"origin_verified": true', b'"origin_verified": false'),
                    valid.replace(b'"rollback_verified": true', b'"rollback_verified": 1'),
                    valid.replace(b'"status": "PASS"', b'"status": "FAIL", "status": "PASS"')]:
            self.origin.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, 'Unexpected evidence'):
                probe.run(probe.arguments(self.verify_args()))

    def test_origin_requires_live_probe_and_clean_url(self):
        args = probe.arguments(['origin', *self.common, *self.endpoint, '--root', str(self.root)])
        bad = dict(probe.origin_observation(args)['probe'], origin_verified=False)
        with patch.object(probe, 'checkout'), patch.object(probe.e2e, 'run', return_value=bad) as run:
            with self.assertRaisesRegex(ValueError, 'Incomplete origin'):
                probe.run(args)
            for url in ('http://example.test', 'https://user:test@example.test', 'https://example.test?pw'):
                args.origin = url
                with self.assertRaises(ValueError):
                    probe.run(args)
            run.assert_called_once()

    def test_wrong_head_or_modified_probe_denied(self):
        with patch.object(probe.subprocess, 'run') as cmd:
            cmd.return_value.stdout = b'wrong\n'
            with self.assertRaisesRegex(ValueError, 'revision'):
                probe.checkout('a' * 40)
            cmd.return_value.stdout = b'a' * 40 + b'\n'
            with self.assertRaisesRegex(ValueError, 'differs'):
                probe.checkout('a' * 40)
