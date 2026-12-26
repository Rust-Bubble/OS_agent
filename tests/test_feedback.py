# 重复窗口不能投第二票；试探失败或证据中断时须回退，两者不应留下相同的失败记录。
import json
from pathlib import Path
import tempfile
import time
import unittest

from oeagent.core import Engine, LoadSkill, Sample
from oeagent.feedback import FeedbackGate, FeedbackSkill, FeedbackTool, TrialMemory


class Actuator:
    current = 'default'

    def apply(self, profile):
        self.current = profile


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.rules = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2))
        self.skill = FeedbackSkill(self.rules, 2.5, 100)
        self.engine = Engine(self.skill, FeedbackGate(self.skill, 2, 1), Actuator())
        self.tick = 0

    def step(self, p99=.3, rate=80, wait=.2, state='fresh', start=None):
        self.tick += 1
        now = self.tick * 200000000
        report = dict(state=state, start_ns=now - 190000000 if start is None else start,
                      end_ns=now, requests=700, p99_ms=p99, progress_per_s=rate, wait_fraction=wait)
        row = self.engine.step(Sample(0, 0, 0, {'application': report}), now / 1e9)
        self.skill.confirmed(row, now)
        return row

    def enter_trial(self):
        self.assertEqual(self.step()['action'], 'debounce')
        self.assertEqual(self.step()['active'], 'throughput')

    def test_duplicate_is_neither_a_vote_nor_a_reset(self):
        self.step(3)
        self.assertEqual(self.step(state='duplicate')['action'], 'hold')
        self.assertEqual(self.step(3)['active'], 'latency')

    def test_queue_required_and_fallback_does_not_consume_missing_metrics(self):
        for _ in range(2):
            self.assertEqual(self.step(3, wait=0)['active'], 'default')
        self.assertEqual(self.step(state='stale')['desired'], 'default')
        self.assertEqual(self.skill.origin, 'rules')

    def test_failed_trial_rolls_back_and_skips_retries_until_recovered(self):
        self.enter_trial()
        self.assertEqual(self.step(3, start=1)['action'], 'hold')
        self.assertEqual(self.step(3)['action'], 'debounce')
        self.assertEqual(self.step(3)['active'], 'default')
        for _ in range(6):
            self.assertEqual(self.step()['action'], 'hold')
        for _ in range(3):
            self.step(rate=110)
        self.enter_trial()

    def test_incomplete_reports_during_trial_restore_previous_profile(self):
        self.enter_trial()
        self.step(state='missing')
        self.assertEqual(self.step(state='invalid')['active'], 'default')
        self.assertTrue(self.skill.blocked)

    def test_confirmed_improvement_and_changed_load(self):
        self.enter_trial()
        self.step(rate=95)
        self.assertIn('verified', self.step(rate=100)['reason'])
        self.assertIsNone(self.skill.previous)
        self.step(3)
        self.assertEqual(self.step(3)['action'], 'cooldown')
        self.step(3)  # Decimal time 1.4 - 0.4 may round below one second.
        self.assertEqual(self.step(3)['active'], 'latency')

    def test_no_progress_is_not_a_gain(self):
        for _ in range(4):
            row = self.step(rate=0)
        self.assertEqual(row['active'], 'default')
        self.assertTrue(self.skill.blocked)

    def test_memory_reloads_only_for_comparable_verified_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'job.json'
            self.skill.memory = TrialMemory(path, {'host': 'a'}, 2.5, 100)
            self.enter_trial()
            self.step(3)
            self.assertFalse(path.exists())
            self.step(3)
            memory = TrialMemory(path, {'host': 'a'}, 2.5, 100)
            self.assertTrue(memory.matches('default', 78))
            self.assertFalse(memory.matches('latency', 78))
            self.assertFalse(memory.matches('default', 55))
            self.assertFalse(TrialMemory(path, {}, 2.5, 100).matches('default', 80))
            self.assertFalse(TrialMemory(path, {'host': 'a'}, 1, 100).matches('default', 80))
            next_skill = FeedbackSkill(self.rules, 2.5, 100, memory)
            report = dict(state='fresh', start_ns=1, p99_ms=.1, progress_per_s=78)
            self.assertEqual(next_skill.decide(Sample(0, 0, 0, {'application': report}))[0], 'default')
            self.assertEqual(next_skill.origin, 'application_memory')
            memory.failure['created'] -= 3601 * 10**9
            self.assertFalse(memory.matches('default', 78))

    def test_interrupted_trial_never_persists_a_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'job.json'
            self.skill.memory = TrialMemory(path, {}, 2.5, 100)
            self.enter_trial()
            self.step(3)
            self.step(state='invalid')
            self.assertFalse(path.exists())
            self.assertTrue(self.skill.blocked)

    def test_validate_group_clock_and_order(self):
        with tempfile.TemporaryDirectory() as folder:
            group = Path(folder)
            path = group / 'metrics.json'
            tool = FeedbackTool(path, group, 1)
            self.assertEqual(tool.read()['state'], 'missing')
            now = time.monotonic_ns()
            report = dict(cgroup_inode=group.stat().st_ino, start_ns=now - 50000000,
                          end_ns=now - 10000000, requests=10, p99_ms=1.,
                          progress_per_s=100, wait_fraction=.1)

            def read(**updates):
                path.write_text(json.dumps(dict(report, **updates)), encoding='utf-8')
                return tool.read()['state']

            self.assertEqual(read(cgroup_inode=-1), 'wrong_group')
            self.assertEqual(read(start_ns=1, end_ns=2), 'stale')
            self.assertEqual(read(end_ns=now + 10**10), 'invalid')
            self.assertEqual(read(wait_fraction=float('nan')), 'invalid')
            self.assertEqual(read(requests=True), 'invalid')
            self.assertEqual(read(), 'fresh')
            self.assertEqual(read(), 'duplicate')
            self.assertEqual(read(end_ns=now), 'overlap')
            path.write_text('{', encoding='utf-8')
            self.assertEqual(tool.read()['state'], 'invalid')
