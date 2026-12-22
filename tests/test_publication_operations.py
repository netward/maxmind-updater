"""Private host matrix with two genuine, small MaxMind fixture releases."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'server'), str(ROOT / 'scripts')]
import accept_publication_operations as ops
import test_publication_writer as fw
from geobase_release import publish
from test_server_release import group


class OperationsAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fw.WriterTests()
        with redirect_stdout(io.StringIO()):
            f.setUp()
        self.addCleanup(f.doCleanups)
        self.work = f.base / 'ops'
        self.work.mkdir(mode=0o700)
        self.config = dict(f.config, disk_guard={'enabled': True, 'min_free_mb': 1,
                                                'min_free_percent': 0},
                           retention={'enabled': True, 'keep_last': 1, 'min_age_hours': 48})

    def publish(self):
        dat, report = self.work/'new.dat', self.work/'report.json'
        dat.write_bytes(group('google', bytes([9] * 4)) + group('private', bytes((10, 0, 0, 0)), 8) +
                        group('us', bytes((1, 1, 1, 1))) + group('cn', bytes((2, 2, 2, 2))))
        report.write_text('{"google":{"cidr_count":1}}')
        with redirect_stdout(io.StringIO()):
            publish(dat, self.f.fixture.public/'geoip.dat', self.config, report)

    def exercise(self):
        with patch.object(ops.host, 'guard', return_value=2**34), redirect_stdout(io.StringIO()):
            return ops.matrix(self.config, self.work, lambda _: None)

    def test_switch_immutable_history_noop_observation_and_retirement(self):
        self.publish()
        prior = self.f.snapshot()
        result = self.exercise()
        self.assertEqual(prior, self.f.snapshot())
        self.assertNotEqual(result['from_geoip_sha256'], result['target_geoip_sha256'])
        self.assertTrue(result['legacy_unchanged'])
        self.assertEqual(result['removed'], 0)
        self.assertFalse(result['production_sla_verified'])
        for key in ('switch', 'noop', 'maintenance', 'retirement', 'client'):
            record = json.loads((self.work/(key+'.json')).read_bytes())
            self.assertFalse(record['promotion_authorized'])
        record = json.loads((self.work/'client.json').read_bytes())
        self.assertEqual(record['geoip_sha256'], result['target_geoip_sha256'])
        self.assertFalse(record['origin_verified'])

    def test_refuse_no_distinct_previous_release_before_enrollment(self):
        with self.assertRaisesRegex(ValueError, 'distinct'):
            self.exercise()
        self.assertFalse((self.work/'enrollment').exists())

    def test_missing_baseline_evidence_cannot_be_substituted(self):
        with self.assertRaises(ValueError):
            ops.previous(self.work / 'evidence.tar.gz')

    def test_worker_command_and_only_one_writable_tree(self):
        cmd = ops.host.sandbox(self.work, [], entrypoint=ops.__file__)
        self.assertIn(str(Path(ops.__file__).resolve()), cmd)
        self.assertIn('--property=PrivateNetwork=yes', cmd)
        self.assertEqual([x for x in cmd if 'ReadWritePaths=' in x],
                         ['--property=ReadWritePaths=' + str(self.work)])
