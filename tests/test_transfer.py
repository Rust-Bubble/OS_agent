# 一轮运行最多贡献一票；检查缺失、冲突或不同负载的记录不能单独否决新试探。
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import Mock, call, patch

from oeagent.core import LoadSkill, Sample
from oeagent.feedback import FeedbackSkill
from oeagent.transfer import TrialIndex, fingerprint


class TransferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'transfer.json'
        self.report = dict(state='fresh', start_ns=1, end_ns=200000001, requests=700,
                           p99_ms=.4, progress_per_s=85, wait_fraction=.01)
        self.features = dict(cores=1, cpu_wait=1, io_wait=0, voluntary=3500)
        self.sample = Sample(1, 1, 0, dict(application=self.report, workload_features=self.features))
        self.trial = dict(features=fingerprint(self.sample, 100), after_ms=[9., 8.])
        self.runs = {str(i): [self.trial] for i in range(5)}

    def load(self, host='a'):
        data = dict(schema='oeagent-risk-v1', environment={'host': 'a'}, runs=self.runs)
        self.path.write_text(json.dumps(data))
        return TrialIndex(self.path, {'host': host})

    def test_use_current_latency_goal_and_only_veto_latency_to_throughput(self):
        rules = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2))
        skill = FeedbackSkill(rules, 2.5, 100, transfer=self.load())
        self.assertEqual(skill.decide(self.sample)[0], 'throughput')
        skill.active = 'latency'
        self.assertEqual(skill.decide(self.sample)[0], 'latency')
        self.assertEqual(skill.origin, 'transfer')
        self.assertEqual(skill.assessment['late'], 5)
        skill.target = 15
        self.assertEqual(skill.decide(self.sample)[0], 'throughput')
        self.assertFalse(skill.assessment['veto'])
        self.report['state'] = 'duplicate'
        skill.decide(self.sample)
        self.assertIsNone(skill.assessment)

    def test_one_vote_per_run_and_nearest_trial_per_source(self):
        safe = dict(features=dict(self.trial['features'], progress=.90), after_ms=[.3, .4])
        self.runs = {'a': [safe, self.trial] * 4, 'b': [self.trial]}
        assessment = self.load().assess(self.sample, 100, 2.5)
        self.assertEqual(assessment, dict(sources=['a', 'b'], late=2, veto=False))

    def test_conflicting_or_incomplete_evidence_cannot_veto(self):
        self.runs['0'] = [dict(self.trial, after_ms=[9, 2.5])]
        self.assertTrue(self.load().assess(self.sample, 100, 2.5)['veto'])
        self.runs['1'] = [dict(self.trial, after_ms=[.5, .4])]
        self.assertFalse(self.load().assess(self.sample, 100, 2.5)['veto'])
        self.runs['1'] = [dict(self.trial, after_ms=[9])]
        with self.assertRaises(ValueError):
            self.load()

    def test_multi_stage_wakes_with_similar_request_rate(self):
        index = self.load()
        self.features['voluntary'] = 7000
        self.assertTrue(index.assess(self.sample, 100, 2.5)['veto'])
        self.features['voluntary'] = 18000
        self.assertFalse(index.assess(self.sample, 100, 2.5)['veto'])

    def test_scope_and_load_change_release_the_veto(self):
        self.assertFalse(self.load('b').assess(self.sample, 100, 2.5)['veto'])
        index = self.load()
        self.features['voluntary'] = 120
        self.assertFalse(index.assess(self.sample, 100, 2.5)['veto'])
        self.features['voluntary'] = 3500
        self.report['requests'] = 50
        self.assertFalse(index.assess(self.sample, 100, 2.5)['veto'])
        del self.sample.extras['workload_features']
        self.assertIsNone(index.assess(self.sample, 100, 2.5))


@unittest.skipUnless(sys.platform == 'linux', 'workload driver uses Linux scheduling')
class DriverTests(unittest.TestCase):
    def test_drain_response_when_request_queue_is_blocked(self):
        from experiments.redis_load import drive
        client = Mock()
        client.recv.return_value = b'ok'
        empty = ([], [], [])
        readable = ([client], [], [])
        times = [0, 0, 1, 2, 500000000, 500000001, 500000002,
                 500000003, 500000004, 500000005, 500000006, 1000000000]
        with patch('experiments.redis_load.time.monotonic_ns', side_effect=times), \
                patch('experiments.redis_load.select.select', side_effect=[empty, empty, readable, readable]):
            sent, received, _ = drive(client, 1, 2, lambda: (), request=b'get', reply=b'ok')
        self.assertEqual(client.method_calls, [call.sendall(b'get'), call.recv(65536)] * 2)
        self.assertEqual(sent, [1, 500000004])
        self.assertEqual(received, [500000002, 500000006])
