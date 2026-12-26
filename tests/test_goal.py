# 只有同一有效窗口同时满足延迟和进度才算达标；系统指标不能单独证明应用目标已满足。
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from oeagent.core import Engine, LoadSkill, Registry, Sample
from oeagent.goal import GoalResult, add_goal_parser, capabilities, selection, validate
from oeagent.policy import build_policy


class FakeActuator:
    current = 'default'

    def apply(self, desired):
        self.current = desired


class GoalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.group = Path(temp.name)
        parser = argparse.ArgumentParser()
        add_goal_parser(parser.add_subparsers())
        self.args = parser.parse_args(['goal', '--cgroup', temp.name, '--target-ms', '2.5',
                                       '--min-progress', '100', '--offline'])
        self.cfg = json.loads(self.args.config.read_text())
        self.registry = Registry()
        self.addCleanup(self.registry.close)
        self.result = GoalResult(2.5, 100, 0)
        self.now = 0

    def setup_policy(self, feedback=True):
        if feedback:
            self.args.feedback = self.group / 'report.json'
        validate(self.args)
        skill, gate, evidence = build_policy(self.args, self.cfg, {0}, self.registry,
                                             LoadSkill(self.cfg['thresholds']))
        self.engine = Engine(skill, gate, FakeActuator())
        self.selected = selection(self.args, evidence)
        return evidence

    def step(self, state='fresh', p99=2.5, progress=100, start=None):
        self.now += 100000000
        extras = {}
        if self.args.feedback:
            extras['application'] = dict(state=state, start_ns=self.now-90000000 if start is None else start,
                                         end_ns=self.now, requests=50, p99_ms=p99,
                                         progress_per_s=progress, wait_fraction=.4)
        sample = Sample(.95, .7, 0, extras)
        row = self.engine.step(sample, self.now/1e9)
        skill = self.engine.skill
        row.update(verified_ns=self.now, rollback=False, decision_source=getattr(skill, 'origin', 'rules'))
        if self.args.feedback:
            row['rollback'] = row['action'] == 'switch' and skill.previous is not None
            skill.confirmed(row, self.now)
        row['measured'] = self.result.record(sample, row)
        return row

    def test_system_metrics_do_not_certify_application_objectives(self):
        self.setup_policy(False)
        self.assertEqual(set(self.selected), {'ProcSensor', 'LoadSkill'})
        self.step()
        self.assertEqual(self.step()['active'], 'throughput')
        self.step()
        self.assertEqual(self.result.latest['status'], 'unknown')
        self.assertFalse(self.result.counts)

    def test_both_objectives_in_one_window_and_no_double_counting(self):
        self.setup_policy()
        self.assertIn('FeedbackTool', self.selected)
        self.assertNotIn('Scx', self.selected)
        self.assertEqual(self.step()['measured']['status'], 'met')
        self.assertIsNone(self.step('duplicate')['measured'])
        self.assertTrue(self.step(progress=99)['measured']['latency_ok'])
        self.assertFalse(self.step(p99=3)['measured']['latency_ok'])
        self.assertEqual(self.result.counts, dict(met=1, missed=2))

    def test_switch_excludes_crossing_report_then_accepts_new_policy(self):
        self.setup_policy()
        self.step(p99=4)
        self.assertEqual(self.step(p99=4)['active'], 'latency')
        self.assertEqual(self.result.latest['status'], 'unknown')
        self.assertIsNone(self.step(start=199999999)['measured'])
        self.assertEqual(self.result.latest['reason'], 'spanning_change')
        self.assertEqual(self.step()['measured']['policy'], 'latency')
        self.assertEqual(self.result.latest['status'], 'met')

    def test_interruption_rolls_back_without_reusing_last_success(self):
        self.setup_policy()
        self.step(p99=1, progress=80)
        self.assertEqual(self.step(p99=1, progress=80)['active'], 'throughput')
        self.step()
        self.assertEqual(self.result.latest['status'], 'met')
        self.step('stale')
        self.assertEqual(self.result.latest['status'], 'unknown')
        self.assertEqual(self.step('missing')['active'], 'default')
        self.assertIn('interrupted', self.result.rollbacks[0]['reason'])
        self.assertEqual(self.result.switches, 2)

    def test_progress_gain_can_still_miss_the_requested_floor(self):
        self.setup_policy()
        self.step(p99=1, progress=70)
        self.step(p99=1, progress=70)
        self.step(p99=1, progress=80)
        row = self.step(p99=1, progress=80)
        self.assertIn('verified progress gain', row['reason'])
        self.assertEqual(self.result.latest['status'], 'missed')
        self.assertEqual(self.result.latest['policy'], 'throughput')
        self.assertEqual(self.result.sources['application'], 4)

    def test_missing_invalid_or_wrong_group_cannot_supply_evidence(self):
        self.setup_policy()
        for state in ('missing', 'invalid', 'wrong_group', 'overlap', 'stale'):
            self.step()
            self.step(state)
            self.assertEqual(self.result.latest, dict(status='unknown', reason=state))

    def test_reject_ambiguous_or_invalid_inputs(self):
        self.args.backlog = self.group / 'report.json'
        with self.assertRaises(ValueError):
            validate(self.args)
        self.args.feedback = self.args.backlog
        with self.assertRaises(ValueError):
            validate(self.args)
        self.args.backlog = None
        self.args.target_ms = float('nan')
        with self.assertRaises(ValueError):
            validate(self.args)

    def test_learning_needs_dedicated_path_and_reports(self):
        self.args.learning = self.group / 'history.json'
        with self.assertRaises(ValueError):
            validate(self.args)
        self.args.feedback = self.args.learning
        with self.assertRaises(ValueError):
            validate(self.args)
        self.args.feedback = self.group / 'app.json'
        self.args.feedback_memory = self.group / 'old.json'
        with self.assertRaises(ValueError):
            validate(self.args)

    def test_plan_only_registers_requested_tools(self):
        self.args.backlog = self.group / 'queue.json'
        self.args.apply = True
        self.setup_policy()
        self.assertEqual(set(self.registry.tools), {'application', 'backlog'})
        self.assertIn('Scx', self.selected)
        self.assertIn('BacklogTool', self.selected)

    @patch('oeagent.policy.environment', return_value={'host': 'a'})
    def test_scoped_experience_and_failure_feed_the_same_policy(self, env):
        self.args.experience = self.group / 'history.json'
        self.args.experience.write_text(json.dumps(dict(version=1, environment={'host': 'b'}, pairs={})))
        self.args.feedback_memory = self.group / 'memory.json'
        self.args.transfer = self.group / 'transfer.json'
        self.args.transfer.write_text(json.dumps(dict(schema='oeagent-risk-v1', environment={}, runs={})))
        evidence = self.setup_policy()
        self.assertEqual(evidence, dict(experience={}, transfer_runs=0, scoped_failure=False))
        env.assert_called_once()
        self.assertFalse(self.args.feedback_memory.exists())
        self.assertIn('TrialMemory', self.selected)

    def test_capability_report_includes_busy_scheduler_and_unenrolled_threads(self):
        (self.group / 'state').write_text('enabled')
        with patch('oeagent.goal.SCX', self.group):
            report = capabilities({'profiles': {}}, [12, 13], [12])
        self.assertEqual(len(report['blockers']), 2)
        self.assertEqual(report['opted_in'], 1)

    def test_recent_assessment_counts_only_valid_windows_of_this_policy(self):
        self.setup_policy()
        self.step(p99=3, progress=90)
        self.step()
        self.step('duplicate')
        self.assertEqual(self.result.assessment()['status'], 'unknown')
        self.step()
        report = self.result.summary()
        self.assertEqual(report['outcome']['status'], 'met')
        self.assertEqual(report['assessment']['status'], 'missed')
        self.assertEqual(report['assessment']['met'], 2)
        self.assertEqual(report['misses'], {'latency': 1, 'progress': 1})
        self.assertEqual(report['by_policy']['default'], {'met': 2, 'missed': 1})
        self.step()
        self.assertEqual(self.result.assessment()['status'], 'met')
        self.step(p99=4)
        self.step(p99=4)
        self.assertEqual(self.result.assessment()['available'], 0)
        self.step()
        self.assertEqual(self.result.assessment()['policy'], 'latency')

    def test_missing_feedback_never_becomes_a_cpu_only_trial(self):
        self.setup_policy()
        for _ in range(15):
            self.assertEqual(self.step('missing')['active'], 'default')
        skill = self.engine.skill
        self.assertEqual(skill.interruptions, 1)
        self.step(start=self.now-1)
        self.assertEqual(skill.valid, 0)
        self.step()
        self.step('duplicate')
        self.step()
        self.assertEqual(skill.phase, 'recovering')
        self.step('stale')
        self.assertEqual(skill.valid, 0)
        for _ in range(3):
            self.step()
        self.assertEqual(skill.recoveries, 1)
        self.assertEqual(self.result.assessment()['status'], 'met')
        self.step(p99=4)
        self.assertEqual(self.step(p99=4)['active'], 'latency')

    def test_valid_data_between_rollback_votes_cannot_cancel_recovery(self):
        self.setup_policy()
        self.step(p99=1, progress=80)
        self.step(p99=1, progress=80)
        self.assertEqual(self.step('wrong_group')['action'], 'debounce')
        self.assertEqual(self.step()['active'], 'default')
        self.assertTrue(self.engine.skill.blocked)
        self.assertEqual(self.result.assessment()['available'], 0)
        for _ in range(3):
            self.step(progress=80)
        self.assertEqual(self.result.assessment()['status'], 'missed')
        self.assertEqual(self.engine.skill.phase, 'tracking')
        self.assertTrue(self.engine.skill.blocked)

    def test_report_selection_and_validation(self):
        from oeagent.goal import select_reports
        self.args.reports_dir = self.group
        (self.group / 'backlog.json').write_text('{}')
        select_reports(self.args)
        self.assertEqual(self.args.feedback, self.group / 'application.json')
        self.assertEqual(self.args.backlog, self.group / 'backlog.json')
        with self.assertRaises(ValueError):
            select_reports(self.args)
        self.args.window_count = 0
        with self.assertRaises(ValueError):
            validate(self.args)
