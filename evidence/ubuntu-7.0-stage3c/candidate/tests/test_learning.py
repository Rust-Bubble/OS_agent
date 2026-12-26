import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from oeagent.core import Engine, Sample
from oeagent.feedback import FeedbackGate
from oeagent.learning import HOUR, TrialHistory
from oeagent.policy import GoalFeedbackSkill
from oeagent.scx import DryRun


class LearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'history.json'
        self.clock = 10 * HOUR
        clock = patch('oeagent.learning.time.time_ns', side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.restart()

    def restart(self, host='a', floor=100):
        self.history = TrialHistory(self.path, dict(host=host), 10, floor)
        self.skill = GoalFeedbackSkill(None, 10, floor, learning=self.history, window_count=3)
        self.engine = Engine(self.skill, FeedbackGate(self.skill, 2, 0), DryRun())
        self.t = 0

    def step(self, progress=60, delay=1, state='fresh', start=None, verify=True):
        self.t += 10
        report = dict(state=state, progress_per_s=progress, p99_ms=delay, wait_fraction=.25,
                      start_ns=self.t-5 if start is None else start, end_ns=self.t)
        sample = Sample(.9, .2, 0, dict(application=report))
        row = self.engine.step(sample, self.t)
        if verify:
            self.skill.confirmed(row, self.t)
        return row

    def trial(self, gain=False, baseline=60):
        self.step(baseline)
        start = self.step(baseline)
        self.assertTrue(start['learning']['started'])
        progress = baseline + (10 if gain else 0)
        self.step(progress)
        end = self.step(progress)
        self.assertEqual(end['learning']['gain'], gain)
        return start['learning']

    def test_failure_reuse_and_drift_budget(self):
        self.trial()
        self.assertEqual(self.step()['learning']['mode'], 'local_skip')
        self.trial(baseline=30)
        self.assertEqual(self.step(10)['learning']['mode'], 'budget')
        self.assertEqual(self.step(10, delay=12)['desired'], 'latency')
        self.restart()
        self.assertEqual(self.trial()['matches'], 1)
        self.restart()
        self.assertEqual(self.step()['learning']['mode'], 'skip')
        self.assertEqual(self.step(30)['learning']['mode'], 'explore')

    def test_verified_severe_failure_protects_only_recent_similar_work(self):
        self.step()
        self.step()
        self.step(delay=20)
        self.step(state='duplicate')
        row = self.step(delay=23)
        self.assertTrue(row['learning']['severe'])
        self.restart()
        event = self.step()['learning']
        self.assertEqual((event['mode'], event['matches'], event['confidence']), ('risk_skip', 1, .5))
        self.assertEqual(self.step(30)['learning']['mode'], 'explore')
        self.restart()
        self.clock += HOUR // 4
        self.assertEqual(self.step()['learning']['mode'], 'explore')

    def test_isolated_spike_does_not_create_severe_failure(self):
        self.step()
        self.step()
        self.step(delay=30, start=10)
        self.step(delay=25)
        self.step(delay=11)
        self.restart()
        self.assertNotIn('severe', self.history.records[-1])
        self.assertEqual(self.step()['learning']['mode'], 'explore')

    def test_severe_window_before_interruption_cannot_trigger_protection(self):
        self.step()
        self.step()
        self.step(delay=22)
        self.step(state='missing')
        self.step(state='missing')
        self.assertFalse(self.path.exists())

    def test_long_running_budget_recovers(self):
        self.trial()
        self.trial(baseline=30)
        self.assertEqual(self.step(10)['learning']['mode'], 'budget')
        later = self.history.refill_ns + 60 * 10**9
        with patch('oeagent.learning.time.monotonic_ns', return_value=later):
            event = self.step(10)['learning']
            self.assertEqual((event['mode'], event['remaining']), ('explore', 1))

    def test_gain_revalidated_then_contradicted(self):
        for _ in range(2):
            self.trial(True)
            self.restart()
        start = self.trial(False)
        self.assertEqual((start['mode'], start['remaining']), ('reuse', 2))
        self.restart()
        event = self.step()['learning']
        self.assertEqual((event['mode'], event['gains'], event['matches']), ('explore', 2, 3))

    def test_decay_expiry_scope_and_clock_reversal(self):
        for _ in range(2):
            self.trial()
            self.restart()
        self.assertEqual(self.step()['learning']['mode'], 'skip')
        self.restart(host='b')
        self.assertEqual(self.step()['learning']['matches'], 0)
        self.restart(floor=120)
        self.assertEqual(self.step()['learning']['matches'], 0)
        self.restart()
        self.clock -= HOUR
        self.assertEqual(self.step()['learning']['matches'], 0)
        self.clock += 2 * HOUR
        event = self.step()['learning']
        self.assertEqual((event['mode'], event['confidence']), ('explore', .5))
        self.restart()
        self.clock += 5 * HOUR
        self.assertEqual(self.step()['learning']['matches'], 0)

    def test_interruption_discards_then_rearms(self):
        self.step()
        self.step()
        self.step(80)
        self.assertEqual(self.step(state='missing')['learning']['mode'], 'discard')
        self.assertEqual(self.step(state='missing')['active'], 'default')
        self.assertFalse(self.path.exists())
        self.step()
        self.step()
        self.trial()
        self.assertEqual(len(self.history.records), 1)

    def test_incomplete_unverified_duplicate_and_spanning_windows(self):
        self.step()
        self.step()
        self.step(80, start=10)
        self.step(80)
        self.step(state='duplicate')
        self.assertFalse(self.path.exists())
        self.step(80, verify=False)
        self.assertFalse(self.path.exists())

    def test_corrupt_file_never_replaced(self):
        self.trial()
        data = json.loads(self.path.read_text())
        data['records'][0]['gain'] = 1
        self.path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            self.restart()
        self.assertEqual(self.path.read_text(), json.dumps(data))

    def test_save_reloads_other_completed_trials(self):
        first = self.history
        self.restart()
        self.trial()
        first.pending = self.history.failed[0].copy()
        for key in ('scope', 'at_ns', 'gain'):
            del first.pending[key]
        first.save(True)
        self.restart()
        self.assertEqual([r['gain'] for r in self.history.records], [False, True])
