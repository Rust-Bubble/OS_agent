import unittest
from pathlib import Path
from unittest.mock import patch

from oeagent.core import LoadSkill, Registry, Sample
from oeagent.sampling import RollingSensor, WakeSkill, light_wakers


class SamplingTests(unittest.TestCase):
    def test_light_sleepers_are_individual_and_identity_checked(self):
        first = (0., 0, {tid: (10, 0, 0, 'worker') for tid in range(5)})
        last = (.1, 0, {0: (10, 1, 3, 'a'), 1: (10, 8, 3, 'b'), 2: (12, 0, 3, 'c'),
                        3: (10, 0, 1, 'd'), 4: (10, 0, 1, 'e'), 5: (10, 0, 5, 'f')})
        # 只有 TID 0 达标：TID 2 已换线程，TID 5 是本帧新出现的线程。
        self.assertEqual(light_wakers(first, last, 100), 1)
        self.assertEqual(light_wakers(last, first, 100), 0)

    def test_wake_guard_requires_pressure_and_respects_io_and_fast_group(self):
        base = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2.))
        skill = WakeSkill(base)
        for pressure, io, wakers, rate, expected in [(.7, 0, 1, 40, 'thread_wake'),
                                                      (.01, 0, 1, 40, 'rules'),
                                                      (.7, .2, 1, 40, 'rules'),
                                                      (.7, 0, 0, 40, 'rules'),
                                                      (.7, 0, 1, 120, 'rules')]:
            features = dict(cores=1.8, voluntary=rate, io_wait=io, cpu_wait=pressure)
            sample = Sample(.9, pressure, .1, dict(workload_features=features, light_wakers=wakers))
            result = skill.decide(sample)
            self.assertEqual(skill.origin, expected)
            if expected == 'thread_wake':
                self.assertEqual(result[0], 'latency')
            else:
                self.assertEqual(result, base.decide(sample))

    @patch('oeagent.sampling.time.sleep')
    @patch('oeagent.sampling.time.monotonic', side_effect=[0, .1, .101, .101, .201, .4, .4, .5])
    @patch('oeagent.sampling.group_snapshot')
    @patch('oeagent.linux.group_path')
    def test_rolling_reuses_only_adjacent_windows(self, path, snapshot, clock, sleep):
        path.return_value = Path('/group')
        snapshot.side_effect = [(t, int(t * 1e6), {}, 0, 0) for t in (0, .1, .201, .4, .5)]
        sensor = RollingSensor(Registry(), {0}, '/group', 'adaptive')
        # 首窗取两帧，紧邻的窗口复用一帧，停顿后的窗口重新取两帧。
        for expected in (2, 3, 5):
            self.assertEqual(sensor.sample(.1).extras['light_wakers'], 0)
            self.assertEqual(snapshot.call_count, expected)
