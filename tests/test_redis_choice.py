# 覆盖校准上下文失配、配对数据稀疏及在线性能退化；检验何时应保留策略、何时回到原生调度。
import unittest

from oeagent.core import Engine, Gate, Sample
from oeagent.redis_choice import ChoiceSkill, select


def measurement(p99, batch=12000):
    return dict(p99_ms=p99, blocks_per_s=batch, window_p90_ms=p99)


def history():
    return dict(version=1, context={'rate': 1000}, pairs=[
        dict(seed=i, default=measurement(1), target=measurement(.4), head=measurement(2))
        for i in range(3)])


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.data = history()

    def pick(self):
        return select(self.data, {'rate': 1000}, 2.5, 9000)['initial']

    def test_repeatable_winner(self):
        self.assertEqual(self.pick(), 'latency')
        self.data['pairs'][0]['target'] = measurement(1.1)
        self.assertEqual(self.pick(), 'latency')
        self.data['pairs'][1]['target'] = measurement(.95)
        self.assertEqual(self.pick(), 'default')

    def test_head_can_win(self):
        for row in self.data['pairs']:
            row['head'] = measurement(.25)
        self.assertEqual(self.pick(), 'throughput')

    def test_respects_both_limits(self):
        for rejected in [measurement(.1, 8900), measurement(2.6)]:
            self.data['pairs'][0]['target'] = rejected
            self.assertEqual(self.pick(), 'default')

    def test_never_reuse_another_load(self):
        self.data['context']['rate'] = 3500
        self.assertEqual(self.pick(), 'default')
        self.data = None
        self.assertEqual(self.pick(), 'default')

    def test_sparse_training(self):
        self.data['pairs'].pop()
        self.assertEqual(self.pick(), 'default')

    def test_reject_bad_input(self):
        self.data['pairs'][2]['seed'] = 1
        with self.assertRaises(ValueError):
            self.pick()
        for v in [0, -1, float('nan'), float('inf'), True]:
            self.data = history()
            self.data['pairs'][0]['target']['p99_ms'] = v
            with self.assertRaises(ValueError):
                self.pick()


class Actuator:
    current = 'latency'

    def apply(self, mode):
        self.current = mode


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.choice = select(history(), {'rate': 1000}, 2.5, 9000)
        self.skill = ChoiceSkill(self.choice, 2.5, 9000, 20)
        self.engine = Engine(self.skill, Gate(1, 0), Actuator())
        self.tick = 0

    def step(self, p99=.3, batch=12000, wait=.5, **kw):
        data = dict(active=self.engine.actuator.current, p99_ms=p99, blocks_per_s=batch,
                    wait_fraction=wait, **kw)
        self.tick += 1
        d = self.engine.step(Sample(0, 0, 0, {'service': data}), self.tick / 20)
        self.skill.confirmed(d)
        return d['active']

    def test_no_release_on_recovery(self):
        for _ in range(200):
            self.assertEqual(self.step(wait=0), 'latency')

    def test_real_regression_even_if_below_absolute_target(self):
        for _ in range(39):
            self.assertEqual(self.step(1.6), 'latency')
        self.assertEqual(self.step(1.6), 'default')
        self.assertEqual(self.step(.1), 'default')

    def test_sustained_progress_loss(self):
        for _ in range(39):
            self.assertEqual(self.step(batch=8500), 'latency')
        self.assertEqual(self.step(batch=8500), 'default')

    def test_transient_loss_clears(self):
        for p99 in [2, .3, 2]:
            for _ in range(20):
                self.assertEqual(self.step(p99), 'latency')

    def test_immediate_rescue_only_if_backed_by_evidence(self):
        self.engine.actuator.current = 'throughput'
        self.assertEqual(self.step(3, wait=.001), 'throughput')
        self.assertEqual(self.step(3), 'latency')
        self.assertEqual(self.step(.2), 'latency')

    def test_head_without_alternative_returns_to_linux(self):
        self.engine.actuator.current = 'throughput'
        self.choice['fallback'] = 'default'
        self.assertEqual(self.step(3), 'default')

    def test_proxy_only_spike(self):
        self.engine.actuator.current = 'throughput'
        self.assertEqual(self.step(4, proxy_p99_ms=3.9, residual_p99_ms=.1), 'throughput')
        self.assertEqual(self.step(7, proxy_p99_ms=4, residual_p99_ms=3), 'latency')

    def test_bad_telemetry_fails_closed(self):
        self.assertEqual(self.step(float('nan')), 'default')
