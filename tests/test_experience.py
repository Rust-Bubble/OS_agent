# 经验必须来自重复的配对收益；环境不匹配、负载不稳定或证据不足时不得沿用结论。
import json
from pathlib import Path
import tempfile
import unittest

from oeagent.core import Engine, Gate, LoadSkill, Sample
from oeagent.experience import (COMPUTE, MIXED, ExperienceSkill, choose, read_history,
                                save_history, stable_context)


class TestActuator:
    current = 'default'

    def apply(self, profile):
        self.current = profile


def paired(rate=100, delay=None):
    timed = delay is not None
    return dict(default=dict(blocks_per_s=100, p99_ms=2 if timed else None),
                throughput=dict(blocks_per_s=rate, p99_ms=3 if timed else None),
                latency=dict(blocks_per_s=rate, p99_ms=delay))


def sample(wakes, cores=2, pressure=.9):
    features = dict(cores=cores, voluntary=wakes, cpu_wait=pressure, io_wait=0)
    return Sample(1, pressure, 0, {'workload_features': features})


class ExperienceTests(unittest.TestCase):
    def test_repeated_gain_required(self):
        win, loss = paired(104), paired(98)
        self.assertIsNone(choose(COMPUTE, [win, win]))
        self.assertEqual(choose(COMPUTE, [win, loss, loss])[0], 'default')
        self.assertEqual(choose(COMPUTE, [win, loss, win])[0], 'throughput')

    def test_timer_gain_requires_throughput_in_same_round(self):
        win, loss = paired(97, 1.8), paired(96, .1)
        self.assertEqual(choose(MIXED, [win, win, loss])[0], 'latency')
        self.assertEqual(choose(MIXED, [win, loss, loss])[0], 'default')

    def test_described_delay_uses_measured_values_even_when_rate_misses(self):
        pairs = [paired(99, 1), paired(99, 1.2), paired(99, 1.4), paired(90, .1)]
        profile, reason = choose(MIXED, pairs)
        self.assertEqual(profile, 'latency')
        self.assertIn('3/4', reason)
        self.assertIn('45.0%', reason)

    def test_inconclusive_timers_keep_live_rules_but_repeated_loss_uses_default(self):
        win, neutral, loss = paired(100, 1), paired(100, 2), paired(100, 3)
        history = {MIXED: [win, neutral, loss]}
        rules = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2))
        skill = ExperienceSkill(rules, history, 2)
        self.assertEqual(skill.decide(sample(180))[0], 'latency')
        self.assertEqual(skill.origin, 'rules_uncertain')
        self.assertEqual(choose(MIXED, [win, loss, loss])[0], 'default')

    def test_unknown_context_uses_rules_and_switch_still_needs_votes(self):
        history = {COMPUTE: [paired()] * 3, MIXED: [paired(99, .5)] * 3}
        rules = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2))
        skill = ExperienceSkill(rules, history, 2)
        engine = Engine(skill, Gate(2, 1), TestActuator())
        self.assertEqual(engine.step(sample(0), 0)['active'], 'default')
        self.assertEqual(skill.origin, 'experience')
        self.assertEqual(engine.step(sample(180), 1)['action'], 'debounce')
        self.assertEqual(engine.step(sample(180), 1.1)['active'], 'latency')
        self.assertEqual(engine.step(sample(0), 1.2)['action'], 'debounce')
        self.assertEqual(engine.step(sample(0), 1.3)['action'], 'cooldown')
        for observation in (sample(0, cores=1), sample(0, pressure=.2), sample(450)):
            self.assertEqual(skill.decide(observation), rules.decide(observation))
            self.assertEqual(skill.origin, 'rules')

    def test_reject_transient_or_ambiguous_training_samples(self):
        cpu = {'sample': {'extras': sample(0).extras}}
        mixed = {'sample': {'extras': sample(200).extras}}
        self.assertIsNone(stable_context([cpu] * 9, 2))
        self.assertIsNone(stable_context([cpu] * 6 + [mixed] * 4, 2))
        self.assertEqual(stable_context([cpu] * 3 + [mixed] * 7, 2), MIXED)

    def test_snapshot_reuse_environment_change_and_bad_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'experience.json'
            history = {COMPUTE: [paired()] * 3}
            env = {'cpus': [0, 1]}
            save_history(path, env, history)
            self.assertEqual(read_history(path, env), history)
            self.assertEqual(read_history(path, {'cpus': [2, 3]}), {})
            for invalid in ({}, paired(float('nan')), paired(100, .2)):
                data = dict(version=1, environment=env, pairs={COMPUTE: [invalid]})
                path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ValueError):
                    read_history(path, env)
