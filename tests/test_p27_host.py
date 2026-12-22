"""Contract checks for the offline acceptance runner. No systemd calls."""
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import accept_p27_host as host


class HostGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = self.root / 'outer-boundary-disposition-test42'
        self.run.mkdir()
        self.archive = self.root / 'pr72-acceptance-outer-boundary-disposition-test42-20261220-230001.tar.gz'
        self.files = {name: b'fixture' for name in host.PR72_FILES}
        self.files['revision.txt'] = (host.PR72 + '\n').encode()
        self.files['pr72-tests.log'] = b'Ran 598 tests in 10.505s\n\nOK\n'
        for name, data in self.files.items():
            (self.run / name).write_bytes(data)

    def pack(self, extra=None):
        with tarfile.open(self.archive, 'w:gz') as t:
            for name in [*self.files, *([extra] if extra else [])]:
                data = self.files.get(name, b'x')
                m = tarfile.TarInfo(name)
                m.size = len(data)
                t.addfile(m, io.BytesIO(data))
        return hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def test_select_only_hash_bound_archive_and_unchanged_files(self):
        pin = self.pack()
        self.assertEqual(len(host.PR72_FILES), 26)
        self.assertEqual(host.pr72_input(self.root, self.archive, pin), (self.run, self.files))
        with self.assertRaises(ValueError):
            host.pr72_input(self.root, self.archive, '0' * 64)
        (self.run / 'torn-receipt.json').write_bytes(b'drift')
        with self.assertRaises(ValueError):
            host.pr72_input(self.root, self.archive, pin)

    def test_duplicate_traversal_and_redirects_refused(self):
        for extra in ('revision.txt', '../extra', 'other'):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                host.pr72_input(self.root, self.archive, self.pack(extra))
        pin = self.pack()
        link = self.run / 'emergency.json'
        link.unlink()
        link.symlink_to('torn-receipt.json')
        with self.assertRaises(ValueError):
            host.pr72_input(self.root, self.archive, pin)

    def test_wrong_revision_and_regression_count_fail_closed(self):
        for name, bad in [('revision.txt', b'other'), ('pr72-tests.log', b'Ran 597 tests in 55s\nOK\n')]:
            before = self.files[name]
            self.files[name] = bad
            (self.run / name).write_bytes(bad)
            with self.subTest(name=name), self.assertRaises(ValueError):
                host.pr72_input(self.root, self.archive, self.pack())
            self.files[name] = before
            (self.run / name).write_bytes(before)

    def test_guard_does_not_weaken_reserves(self):
        source = {'disk_guard': {'enabled': False, 'min_free_mb': 1}}
        self.assertEqual(host.guarded(source)['disk_guard'], {'enabled': True, 'min_free_mb': 10240})
        self.assertFalse(source['disk_guard']['enabled'])
        large = {'disk_guard': {'enabled': True, 'min_free_mb': 12000, 'min_free_percent': 20}}
        self.assertEqual(host.guarded(large), large)
        with patch.object(host.shutil, 'disk_usage') as disk:
            disk.return_value.free = host.FLOOR + 19
            with self.assertRaises(ValueError):
                host.guard(self.root, 20)

    def test_only_disposable_output_is_writable(self):
        work = self.root / 'work'
        command = host.sandbox(work, ['--revision', 'a' * 40])
        self.assertIn('--property=PrivateNetwork=yes', command)
        self.assertIn('--property=ProtectSystem=strict', command)
        self.assertEqual([x for x in command if 'ReadWritePaths=' in x],
                         ['--property=ReadWritePaths=' + str(work)])
        self.assertIn('--property=PrivateTmp=yes', command)
        self.assertIn('--property=NoNewPrivileges=yes', command)

    def test_worker_failure_reports_private_log_location_and_propagates_exit(self):
        from contextlib import redirect_stderr
        from subprocess import CompletedProcess
        err = io.StringIO()
        work = self.root

        def fail(command, stdout, stderr):
            stdout.write(b'private diagnostic content')
            return CompletedProcess(command, 31)

        with patch.object(host.subprocess, 'run', side_effect=fail), redirect_stderr(err):
            with self.assertRaises(SystemExit) as exc:
                host.run_unit(work, [])
        self.assertEqual(exc.exception.code, 31)
        self.assertEqual((work / 'service.log').read_bytes(), b'private diagnostic content')
        self.assertIn(str(work / 'service.log'), err.getvalue())
        self.assertIn(str(work / 'progress.jsonl'), err.getvalue())
        self.assertNotIn('private diagnostic content', err.getvalue())
        self.assertFalse((work / 'evidence.tar.gz').exists())

    def test_reject_partial_repeat_or_pin_drift(self):
        geo, mod = '1' * 64, '2' * 64
        first = dict(geoip_sha256=geo, module_sha256=mod, generation=3, changed=True,
                     rebuilt=True, export={'changed': True}, promotion_authorized=False)
        repeat = dict(first, changed=False, rebuilt=False, export={'changed': False})
        host.verify_writes(first, repeat, geo)
        for key, wrong in [('geoip_sha256', mod), ('generation', 4), ('changed', True),
                           ('rebuilt', True), ('promotion_authorized', True), ('export', {'changed': True})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                host.verify_writes(first, dict(repeat, **{key: wrong}), geo)

    def writer_fixture(self):
        import test_publication_writer as fixtures
        fixture = fixtures.WriterTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        source = fixture.fixture.source
        (source / 'config.yaml').write_text('test fixture')
        self.enterContext(patch.object(host, 'BASE', source))
        return fixture

    def test_legacy_layout_and_disk_rejected_before_historical_planning(self):
        fixture = self.writer_fixture()
        unknown = host.BASE / 'geobase' / '.publication-txn'
        unknown.mkdir()
        with patch.object(host, 'planning') as planning, patch.object(host, 'guard') as guard:
            with self.assertRaisesRegex(ValueError, 'publication-txn'):
                host.matrix(fixture.config, self.root, None, lambda _: None)
            unknown.rmdir()
            guard.side_effect = ValueError('space unavailable')
            with self.assertRaisesRegex(ValueError, 'space unavailable'):
                host.matrix(fixture.config, self.root, None, lambda _: None)
            planning.assert_not_called()
        self.assertFalse((self.root / 'enrollment').exists())

    def test_pin_and_disk_rechecked_after_historical_planning(self):
        import test_publication_writer as fixtures
        from test_publication_migration import INSTALLER_README
        fixture = self.writer_fixture()
        inputs = {'module_sources': str(fixture.sources),
                  'module_source_hashes': fixtures.writer.r.check_sources(fixture.sources)}
        with patch.object(host, 'planning', return_value=inputs) as planning, \
                patch.object(host, 'guard', side_effect=[None, ValueError('space changed')]):
            with self.assertRaisesRegex(ValueError, 'space changed'):
                host.matrix(fixture.config, self.root, None, lambda _: None)
            self.assertIs(planning.call_args.args[0], fixture.config)

        def drift(*args):
            (host.BASE / 'geobase' / 'README.txt').write_bytes(INSTALLER_README)
            return inputs

        with patch.object(host, 'planning', side_effect=drift), patch.object(host, 'guard'):
            with self.assertRaisesRegex(ValueError, 'plan changed'):
                host.matrix(fixture.config, self.root, None, lambda _: None)
        self.assertFalse((self.root / '.enrollment.migrating').exists())
        self.assertFalse((self.root / 'enrollment').exists())

    def test_integrated_enroll_writer_cache_client_and_retire(self):
        # The converter, installed path and filesystem capacity are synthetic.
        # Exercise the actual migration, module, export, client and retirement.
        from functools import partial
        import test_publication_writer as fixtures
        from test_publication_migration import INSTALLER_README
        fixture = self.writer_fixture()
        (host.BASE / 'geobase' / 'README.txt').write_bytes(INSTALLER_README)
        original = fixture.snapshot()
        inputs = {'module_sources': str(fixture.sources),
                  'module_source_hashes': fixtures.writer.r.check_sources(fixture.sources)}
        with patch.object(host, 'planning', return_value=inputs), patch.object(host, 'guard'), \
                patch.object(host, 'guarded', side_effect=lambda config: config), \
                patch.object(fixtures.writer, 'run', partial(fixtures.writer.run,
                                                           builder=fixture.fixture.converter)):
            report = host.matrix(fixture.config, self.root, None, lambda _: None)
        self.assertEqual(fixture.calls, 1)
        self.assertEqual(fixture.snapshot(), original)
        for folder in ('export', 'enrollment'):
            self.assertFalse(list((self.root / folder).rglob('README.txt')))
        import json
        self.assertEqual(json.loads((self.root / 'client.json').read_bytes())['status'], 'PASS')
        retired = json.loads((self.root / 'retirement.json').read_bytes())
        self.assertEqual(retired['geoip'], report['geoip_sha256'])
        self.assertEqual(retired['module'], report['module_sha256'])

    def test_bundle_excludes_unselected_files(self):
        (self.root / 'private.csv').write_text('never include')
        host.save(self.root, 'report.json', {'status': 'PASS'})
        dst = host.bundle(self.root, ['report.json'])
        with tarfile.open(dst) as t:
            self.assertEqual(set(t.getnames()), {'report.json', 'SHA256SUMS'})
            self.assertNotIn(b'never include', t.extractfile('report.json').read())
        with self.assertRaises(FileExistsError):
            host.bundle(self.root, ['report.json'])


if __name__ == '__main__':
    unittest.main()
