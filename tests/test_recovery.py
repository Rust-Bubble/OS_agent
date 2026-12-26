# 积压保护有独立的观测时钟；单次尖峰不应触发回退，恢复也不能只看一个正常窗口。
import json
import tempfile
import time
import unittest
from pathlib import Path

from oeagent.core import Engine, LoadSkill, Sample
from oeagent.feedback import BacklogGuard, BacklogTool, FeedbackGate, FeedbackSkill


class Actuator:
    current = 'latency'

    def apply(self, desired):
        self.current = desired


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        rules = LoadSkill(dict(busy=.7, pressure=.12, wake_ms=2))
        self.skill = FeedbackSkill(rules, 2.5, 100, guard=BacklogGuard())
        self.skill.active = 'latency'
        self.gate = FeedbackGate(self.skill, 2, 1)
        self.engine = Engine(self.skill, self.gate, Actuator())
        self.now = 0

    def step(self, pending=40, age_ms=12, wait=.6, state='fresh', report='duplicate'):
        self.now += 100000000
        queue = dict(state=state, start_ns=self.now-20000000, end_ns=self.now,
                     pending=pending, oldest_ns=age_ms*1000000, wait_fraction=wait)
        app = dict(state=report, p99_ms=4., progress_per_s=120., wait_fraction=.8,
                   start_ns=self.now-90000000, end_ns=self.now)
        sample = Sample(.9, .7, 0, dict(application=app, backlog=queue))
        row = self.engine.step(sample, self.now/1e9)
        self.skill.confirmed(row, self.now)
        return row

    def test_backlog_preempts_stale_and_duplicate_reports_during_cooldown(self):
        self.gate.committed(0)
        self.assertEqual(self.step()['action'], 'debounce')
        self.assertEqual(self.step(report='stale')['active'], 'default')
        self.assertTrue(self.skill.guard.draining)
        self.assertTrue(self.skill.blocked)
        self.assertIsNone(self.skill.previous)

    def test_one_spike_or_no_cpu_wait_does_not_trigger(self):
        for kwargs in [dict(age_ms=4), dict(wait=.02), dict(pending=1),
                       dict(state='stale'), dict(state='duplicate'), dict(state='wrong_group')]:
            self.assertEqual(self.step()['action'], 'debounce')
            self.assertEqual(self.step(**kwargs)['active'], 'latency')
        self.assertFalse(self.skill.guard.draining)

    def test_default_holds_for_cooldown_and_three_clear_samples(self):
        self.step()
        self.step()
        for _ in range(6):
            self.assertEqual(self.step(age_ms=1, report='fresh')['active'], 'default')
        for _ in range(6):
            self.assertEqual(self.step(report='fresh')['active'], 'default')
        for _ in range(2):
            self.assertEqual(self.step(age_ms=1, report='fresh')['action'], 'hold')
        self.assertEqual(self.step(age_ms=1, report='fresh')['action'], 'debounce')
        self.assertEqual(self.step(age_ms=1, report='fresh')['active'], 'latency')

    def test_does_not_interrupt_throughput_trial_rollback(self):
        self.skill.active = self.engine.actuator.current = 'throughput'
        self.skill.previous = 'latency'
        self.step(report='fresh')
        self.assertEqual(self.step(report='fresh')['active'], 'latency')
        self.assertFalse(self.skill.guard.draining)

    def test_optional_queue_data_has_its_own_clock_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            group = Path(directory)
            path = group / 'backlog.json'
            tool = BacklogTool(path, group, .15)
            now = time.monotonic_ns()
            record = dict(cgroup_inode=group.stat().st_ino, start_ns=now-20000000, end_ns=now,
                          pending=2, oldest_ns=5000000, wait_fraction=.4)
            for changes in (dict(pending=True), dict(pending=0), dict(oldest_ns=-1), dict(wait_fraction=1.1)):
                path.write_text(json.dumps(dict(record, **changes)))
                self.assertEqual(tool.read()['state'], 'invalid')
            path.write_text(json.dumps(record))
            self.assertEqual(tool.read()['state'], 'fresh')
            self.assertEqual(tool.read()['state'], 'duplicate')
