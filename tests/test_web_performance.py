# 用临时实验目录区分等待、现场窗口和完成态，并验证不同配置的结果不会被错误配对。
import json
import os
from pathlib import Path
import tempfile
import unittest

from web.probe import experiment, measurements


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_dir(self, arm, **args):
        path = self.root / arm
        path.mkdir()
        env = dict(args=dict(arm=arm, out=str(path), sample_hz=20, target_ms=2.5, **args))
        (path / 'environment.json').write_text(json.dumps(env))
        return path

    def test_live_window(self):
        self.assertEqual(experiment(self.root)['state'], 'waiting')
        path = self.run_dir('adaptive', rate=200)
        row = dict(sample=dict(interval=2, p99_ms=0, wait_fraction=.25, blocks_per_s=60),
                   decision=dict(action='switch', active='latency'))
        (path / 'actions.jsonl').write_bytes(
            json.dumps(row).encode() + b'\nnot-json\n{"unfinished":')
        view = experiment(self.root)
        self.assertEqual(view['state'], 'collecting')
        self.assertEqual(view['points'], [dict(t=.15, p99_ms=0, wait_pct=25, blocks_per_s=60)])
        self.assertEqual(view['switches'][0]['active'], 'latency')
        for p in path.iterdir():
            os.utime(p, (1000000000, 1000000000))
        self.assertEqual(experiment(self.root)['state'], 'stale')

    def test_complete_and_pairing(self):
        for arm in ('default', 'adaptive'):
            path = self.run_dir(arm, rate=10)
            (path / 'actions.jsonl').write_text('{"sample":{"interval":0,"p99_ms":10}}\n')
            (path / 'windows.jsonl').write_text('{"second":0,"p99_ms":2}\n')
            (path / 'complete.json').write_text(json.dumps(
                dict(requests=90, elapsed_s=10, p99_ms=4 if arm == 'default' else 3)))
        view = experiment(self.root)
        self.assertEqual(view['state'], 'complete')
        self.assertEqual(view['points'], [dict(t=1, p99_ms=2)])
        self.assertEqual([row['p99_ms'] for row in view['comparison']], [4, 3])
        self.assertEqual(view['summary']['qps'], 9)
        env_file = path / 'environment.json'
        env = json.loads(env_file.read_text())
        env['args']['rate'] = 20
        env_file.write_text(json.dumps(env))
        self.assertTrue(experiment(self.root)['mismatch'])
        self.assertNotIn('comparison', experiment(self.root))

    def test_generic_values(self):
        row = dict(error_pct=0, progress_per_s=9, p50_ms=1, p95_ms=float('nan'),
                   p99_ms=-1, misses=None, qps=False, service_wait_ns=500000,
                   usage_start=dict(controller_ns=1, wall_ns=1),
                   usage_end=dict(controller_ns=3, wall_ns=11))
        self.assertEqual(measurements(row), dict(error_pct=0, progress_per_s=9,
                         p50_ms=1, wait_ms=.5, agent_cpu_pct=20))
