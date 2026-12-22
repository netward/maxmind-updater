"""Actual publication, migration, crash recovery and export. Stub only the converter pipeline."""
import hashlib
import os
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "scripts")]
import publication_migration as migration
import publication_writer as writer
import publication_export as export
import test_integrated_preparation as fixtures
from test_server_release import group
from geobase_release import publish, sha256


class WriterTests(unittest.TestCase):
    def setUp(self):
        prep = fixtures.IntegratedPreparationTests()
        self.addCleanup(prep.doCleanups)
        f, self.sources, self.module = prep.fresh()
        self.fixture = f.f
        self.config = self.fixture.config
        self.config['module'] = {'enabled': True}
        self.config['paths']['base_dir'] = str(self.fixture.source)
        self.base = self.fixture.root
        self.destination, self.edge = self.base/'coordinated', self.base/'delivery'
        self.coord = self.destination/'coordination'
        self.original = self.snapshot()
        self.pin = migration.plan_sha256(migration.plan(self.config, self.destination))
        migration.apply(self.config, self.destination, self.pin)
        self.octet = 8
        self.calls = 0

        def build(base, config, generated, builder, **kwargs):
            self.calls += 1
            dat, report = generated/'geoip.dat', generated/'report.json'
            dat.write_bytes(group('google', bytes([self.octet] * 4)) +
                            group('private', bytes((10, 0, 0, 0)), 8) +
                            group('us', bytes((1, 1, 1, 1))) + group('cn', bytes((2, 2, 2, 2))))
            report.write_text('{"google":{"cidr_count":1}}')
            return publish(dat, Path(config['paths']['output_geoip_path']), config, report, **kwargs)

        for name, func in (('generate_asn_groups.generate', lambda b, c, d: d.mkdir(exist_ok=True)),
                           ('build_geoip_dat.build_geoip', build)):
            mock = patch(name, side_effect=func)
            mock.start()
            self.addCleanup(mock.stop)

    def snapshot(self):
        return {p.relative_to(self.fixture.public): sha256(p)
                for p in self.fixture.public.rglob('*') if p.is_file()}

    def write(self, callback=lambda _: None):
        return writer.run(self.config, self.destination, self.pin, sources=self.sources,
                          export=self.edge, builder=self.fixture.converter, checkpoint=callback)

    def recover(self, intent=None):
        return writer.recover(self.config, self.destination, self.pin, intent_sha256=intent)

    def kill(self, point):
        pid = os.fork()
        if pid == 0:
            try:
                def checkpoint(name):
                    if name == point:
                        os.kill(os.getpid(), signal.SIGKILL)
                self.write(checkpoint)
            finally:
                os._exit(100)
        status = os.waitpid(pid, 0)[1]
        self.assertTrue(os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL, point)

    def test_module_only_and_unchanged_repeat_no_new_epoch(self):
        first = self.write()
        self.assertTrue(first['rebuilt'] and first['changed'])
        self.assertEqual(first['generation'], 2)
        self.assertEqual(first['module_sha256'], hashlib.sha256(self.module.render()).hexdigest())
        self.assertFalse(first['promotion_authorized'])
        second = self.write()
        self.assertEqual(first['generation'], second['generation'])
        self.assertFalse(second['changed'] or second['rebuilt'] or second['export']['changed'])
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.original, self.snapshot())

    def test_two_commits_and_noop(self):
        self.octet = 9
        r = self.write()
        self.assertEqual(r['generation'], 3)
        self.assertEqual(export.inspect(self.edge)['geoip_sha256'], r['geoip_sha256'])
        self.assertEqual(self.write()['generation'], 3)
        self.assertEqual(self.original, self.snapshot())

    def test_later_geoip_only(self):
        self.write()
        self.octet = 9
        self.fixture.converter.write_bytes(b'changed test converter')
        result = self.write()
        self.assertEqual(result['generation'], 3)
        self.assertEqual(self.write()['generation'], 3)
        self.assertEqual(self.calls, 2)

    def test_kill_between_commits_never_exports_mixed_pair(self):
        self.octet = 9
        self.kill('after-geo')
        intent = self.coord/'.integrated-cycle.json'
        digest = sha256(intent)
        self.assertFalse(self.edge.exists())
        with self.assertRaises(ValueError):
            self.write()
        with self.assertRaises(ValueError):
            self.recover('0'*64)
        self.assertEqual(sha256(intent), digest)
        report = self.recover(digest)
        self.assertFalse(intent.exists() or self.edge.exists())
        self.assertEqual(report['action'], 'resume')
        r = self.write()
        self.assertFalse(r['changed'] or r['rebuilt'])
        self.assertEqual(r['generation'], 3)

    def test_kill_inside_geoip_requires_disposition_and_fresh_build(self):
        self.octet = 9
        self.kill('geo:hot-imported')
        path = self.coord/'.integrated-cycle.json'
        digest = sha256(path)
        outcome = self.recover(digest)
        self.assertEqual(outcome['action'], 'disposition')
        self.assertFalse(self.edge.exists() or path.exists())
        self.assertTrue((self.coord/f'disposed-{digest}.json').is_file())
        self.assertTrue(self.write()['changed'])

    def test_kill_module_only(self):
        self.kill('module:intent-committed')
        self.assertFalse(self.edge.exists())
        self.recover()
        self.assertTrue(self.write()['changed'])

    def test_export_retry_after_sigkill(self):
        self.kill('export-before-switch')
        self.assertFalse((self.edge/'current').exists())
        self.recover()
        result = self.write()
        self.assertFalse(result['changed'])
        self.assertTrue(result['export']['changed'])

    def test_wrong_deployment_or_missing_lock_no_reinitialization(self):
        self.pin = '0'*64
        with self.assertRaises(ValueError):
            self.write()
        self.pin = migration.verify(self.config, self.destination)['plan_sha256']
        lock = self.coord/'prepare.lock'
        lock.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.write()
        self.assertFalse(lock.exists() or self.edge.exists())

    def test_tampering_during_prepare_no_export(self):
        def checkpoint(name):
            if name == 'prepared':
                self.fixture.converter.write_bytes(b'other converter')
        with self.assertRaises(ValueError):
            self.write(checkpoint)
        self.assertFalse(self.edge.exists())
        self.assertEqual(self.original, self.snapshot())

    def test_unrelated_stale_receipt_blocks_writer_and_recovery(self):
        (self.coord/'.safe-replan.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.write()
        with self.assertRaises(ValueError):
            self.recover()
        self.assertFalse(self.edge.exists())

    def test_no_implicit_legacy_or_export_overlap(self):
        self.edge = self.fixture.public
        with self.assertRaises(ValueError):
            self.write()
        self.assertEqual(self.original, self.snapshot())
        self.assertEqual(self.calls, 0)

    def test_denies_disabled_module_and_unknown_scratch(self):
        for option in (None, {}, {'enabled': False}, {'enabled': 'true'}):
            config = dict(self.config, module=option)
            with self.assertRaisesRegex(ValueError, 'module.enabled'):
                writer.run(config, self.destination, self.pin, sources=None, export=self.edge)
        (self.coord/'disposed-unrelated.preparing').touch()
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.calls, 0)

    def test_no_deletion_of_unrelated_stage(self):
        extra = self.destination/'downloaded-module'
        def checkpoint(name):
            if name == 'prepared':
                extra.mkdir(mode=0o700)
                (extra/'external').write_text('preserve')
        with self.assertRaisesRegex(ValueError, 'Unexpected writer stage'):
            self.write(checkpoint)
        self.assertEqual((extra/'external').read_text(), 'preserve')
        self.assertFalse(self.edge.exists())

    def test_recovery_after_first_fence_before_journal(self):
        self.octet = 9
        with patch.object(writer.r.prepared, 'publish_sealed', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.write()
        result = self.recover(sha256(self.coord/'.integrated-cycle.json'))
        self.assertEqual(result['action'], 'disposition')
        self.assertFalse(self.edge.exists())
        self.assertTrue(self.write()['changed'])

    def test_selected_cycle_completion_uses_frozen_pair(self):
        self.octet = 9
        self.kill('after-geo')
        self.fixture.converter.write_bytes(b'changed later')
        (self.sources/'dlc.dat').write_bytes(b'different sources')
        result = self.recover(sha256(self.coord/'.integrated-cycle.json'))
        self.assertEqual(result['action'], 'resume')
        self.assertFalse(self.edge.exists())

    def test_foreign_export_rejected_before_builder(self):
        self.write()
        self.destination = self.base/'second'
        self.pin = migration.plan_sha256(migration.plan(self.config, self.destination))
        migration.apply(self.config, self.destination, self.pin)
        with self.assertRaisesRegex(ValueError, 'enrollment mismatch'):
            self.write()
        self.assertEqual(self.calls, 1)

    def test_retention_uses_protected_transaction_and_preserves_delivery(self):
        with self.assertRaisesRegex(ValueError, 'disabled'):
            writer.retain(self.config, self.destination, self.pin)
        self.config['retention'] = {'enabled': True, 'keep_last': 1, 'min_age_hours': 48}
        self.destination = self.base/'retained'
        self.pin = migration.plan_sha256(migration.plan(self.config, self.destination))
        migration.apply(self.config, self.destination, self.pin)
        self.octet = 9
        current = self.write()
        delivery = export.inspect(self.edge)
        result = writer.retain(self.config, self.destination, self.pin)
        self.assertEqual(result['generation'], current['generation']+1)
        self.assertEqual(result['removed'], 0)
        self.assertEqual(export.inspect(self.edge), delivery)
        self.assertFalse(self.write()['changed'])

    def test_retired_writer_denied_with_no_writes(self):
        migration.rollback(self.config, self.destination, self.pin)
        with self.assertRaisesRegex(ValueError, 'retired'):
            self.write()
        self.assertFalse(self.edge.exists())
        self.assertEqual(self.calls, 0)

    def test_existing_pair_remains_readable_until_export_switch(self):
        self.write()
        previous = export.inspect(self.edge)
        self.octet = 9
        self.fixture.converter.write_bytes(b'changed test converter')
        self.kill('export-before-switch')
        self.assertEqual(export.inspect(self.edge), previous)
        self.recover()
        result = self.write()
        self.assertTrue(result['export']['changed'])
        self.assertNotEqual(export.inspect(self.edge)['geoip_sha256'], previous['geoip_sha256'])
        self.assertEqual(self.original, self.snapshot())
