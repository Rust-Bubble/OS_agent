# 区分 CPU 排队、代理延迟和短时尖峰，并验证吞吐试探的回退条件与重试额度。
import unittest

from oeagent.core import Engine, Gate, Sample
from oeagent.scx import DryRun
from oeagent.service import InterferenceSkill, PolicyMeasurement, RollbackGate, ServiceSkill


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.skill = ServiceSkill([PolicyMeasurement('throughput', 2.03, 16400),
                                   PolicyMeasurement('latency', .24, 15900)])
        self.engine = Engine(self.skill, Gate(2, 1), DryRun())
        self.engine.actuator.apply('throughput')

    def window(self, second, observed, wait=.5):
        data = dict(active=self.engine.actuator.current, target_ms=2.5,
                    p99_ms=observed, wait_fraction=wait)
        decision = self.engine.step(Sample(0, 0, 0, {'service': data}), second)
        self.skill.confirmed(decision, data)
        return decision['action']

    def test_isolated_spike_does_not_poison_profile(self):
        self.assertEqual(self.window(1, 3), 'debounce')
        self.assertEqual(self.window(2, 1.9), 'hold')
        self.assertEqual(self.window(3, 3), 'debounce')
        self.assertEqual(self.window(4, 3), 'switch')
        self.assertEqual(self.window(5, .3), 'hold')
        self.assertEqual(self.window(6, 4), 'hold')
        self.assertEqual(self.skill.set_target(3)[0], 'throughput')

    def test_missing_or_low_queue_delay(self):
        for second, wait in enumerate((0, .001, float('nan'))):
            self.assertEqual(self.window(second, 4, wait), 'hold')

    def test_explicit_budget(self):
        self.assertEqual(self.skill.set_target(2.5)[0], 'throughput')
        self.assertEqual(self.skill.set_target(1)[0], 'latency')
        self.assertIn('fallback', self.skill.set_target(.1)[1])
        with self.assertRaises(ValueError):
            self.skill.set_target(float('nan'))


class InterferenceTests(unittest.TestCase):
    def setUp(self):
        self.skill = InterferenceSkill(2.5, 9000)
        self.engine = Engine(self.skill, Gate(2, .25), DryRun())
        self.engine.actuator.apply('throughput')

    def step(self, now, p99, wait=.5, wakes=250, blocks=11000, **measurements):
        data = dict(active=self.engine.actuator.current, p99_ms=p99, wait_fraction=wait,
                    other_wakes_per_s=wakes, blocks_per_s=blocks, **measurements)
        decision = self.engine.step(Sample(0, 0, 0, {'service': data}), now)
        self.skill.confirmed(decision)
        return decision['action']

    def test_no_queue_or_isolated_spike(self):
        self.assertEqual(self.step(0, 4, wait=0), 'hold')
        self.assertEqual(self.step(.05, 4, wait=.001), 'hold')
        self.assertEqual(self.step(.10, 3), 'debounce')
        self.assertEqual(self.step(.15, 2), 'hold')

    def test_enter_and_release_on_observed_wakes(self):
        self.assertEqual(self.step(1, 3), 'debounce')
        self.assertEqual(self.step(1.05, 3), 'switch')
        self.assertEqual(self.step(2, .2), 'hold')
        self.assertEqual(self.step(3, .2, wakes=0), 'debounce')
        self.assertEqual(self.step(3.05, .2, wakes=0), 'switch')
        self.assertEqual(self.engine.actuator.current, 'throughput')

    def test_runnable_interferer_can_stop_waking(self):
        self.step(0, 1.9, wakes=0, blocks=16000)
        self.step(1, 3)
        self.step(1.05, 3)
        for index in range(5):
            self.assertEqual(self.step(2 + index * .05, .2, wakes=0), 'hold')
        self.step(3, .2, wakes=0, blocks=15200)
        self.assertEqual(self.step(3.05, .2, wakes=0, blocks=15200), 'switch')

    def test_batch_guard_allows_one_retry_per_episode(self):
        self.step(1, 3)
        self.step(1.05, 3)
        for now in (2, 2.05, 2.10):
            self.step(now, .2, blocks=8000)
        self.assertEqual(self.step(2.15, .2, blocks=8000), 'switch')
        self.step(2.5, 3)
        self.assertEqual(self.step(2.55, 3), 'switch')
        for index in range(6):
            self.assertEqual(self.step(3 + index * .05, .2, blocks=8000), 'hold')

    def test_proxy_delay_alone_and_mixed_queueing(self):
        for now in (1, 1.05):
            self.assertEqual(self.step(now, 6, wakes=0, proxy_p99_ms=4,
                                       residual_p99_ms=2), 'hold')
        self.step(2, 7, proxy_p99_ms=4, residual_p99_ms=3)
        self.assertEqual(self.step(2.05, 7, proxy_p99_ms=4, residual_p99_ms=3), 'switch')
        self.step(3, 4.5, wakes=0, proxy_p99_ms=4, residual_p99_ms=.5)
        self.assertEqual(self.step(3.05, 4.5, wakes=0, proxy_p99_ms=4,
                                   residual_p99_ms=.5), 'switch')

    def test_proxy_shorter_than_target_and_invalid_telemetry(self):
        self.assertEqual(self.step(1, 3, proxy_p99_ms=1, residual_p99_ms=2), 'debounce')
        self.assertEqual(self.step(1.05, 3, proxy_p99_ms=4, residual_p99_ms=1), 'hold')
        self.assertEqual(self.step(1.10, 3, proxy_p99_ms=1), 'hold')
        self.assertEqual(self.step(1.15, 3, proxy_p99_ms=1, residual_p99_ms=2), 'debounce')

    def test_release_without_periodic_wakes(self):
        self.step(1, 3, wakes=0)
        self.assertEqual(self.step(1.05, 3, wakes=0), 'switch')
        self.step(2, .2, wakes=0)
        self.assertEqual(self.step(2.05, .2, wakes=0), 'switch')

    def test_retry_budget_resets_after_quiet_period(self):
        self.step(0, 1.9, wakes=0, blocks=16000)
        for start in (1, 4):
            self.step(start, 3)
            self.assertEqual(self.step(start + .05, 3), 'switch')
            for offset in (1, 1.05, 1.10):
                self.step(start + offset, .2, blocks=8000)
            self.assertEqual(self.step(start + 1.15, .2, blocks=8000), 'switch')
            self.step(start + 2, 1.9, wakes=0, blocks=16000)

    def enable_guard(self):
        self.skill = InterferenceSkill(2.5, 9000, guarded=True)
        self.engine = Engine(self.skill, Gate(2, .25), DryRun())
        self.engine.actuator.apply('throughput')
        self.step(0, 2, wakes=0, blocks=16000)

    def test_guard_filters_quiet_spikes_but_allows_persistent_latency(self):
        self.enable_guard()
        for now in (.02, .04, .06, .08, .10, .12):
            p99 = 2 if now == .06 else 3
            expected = 'debounce' if now == .12 else 'hold'
            self.assertEqual(self.step(now, p99, wakes=0, blocks=16000), expected)
        self.assertEqual(self.step(.14, 3, wakes=0, blocks=16000), 'switch')

    def test_guard_accepts_competing_wakes_or_progress_loss(self):
        for wakes, blocks in ((150, 16000), (0, 12000)):
            self.enable_guard()
            self.assertEqual(self.step(.02, 3, wakes=wakes, blocks=blocks), 'debounce')
            self.assertEqual(self.step(.04, 3, wakes=wakes, blocks=blocks), 'switch')

    def test_guard_resets_after_missing_or_external_delay(self):
        for extra in ({'wait': 0}, {'wait': float('nan')}, {'proxy_p99_ms': 3, 'residual_p99_ms': 1}):
            self.enable_guard()
            for now in (.02, .04):
                self.step(now, 4, wakes=0, blocks=16000)
            self.step(.06, 4, wakes=0, blocks=16000, **extra)
            self.assertEqual(self.step(.08, 4, wakes=0, blocks=16000), 'hold')

    def test_failed_batch_trial_rolls_back_only_after_two_queued_votes(self):
        self.enable_guard()
        self.engine.gate = RollbackGate(self.skill)
        self.step(.02, 3)
        self.assertEqual(self.step(.04, 3), 'switch')
        for now in (.40, .42, .44):
            self.step(now, .3, blocks=8000)
        self.assertEqual(self.step(.46, .3, blocks=8000), 'switch')
        self.assertEqual(self.step(.48, 3), 'debounce')
        self.assertEqual(self.step(.50, 3, wait=0), 'hold')
        self.assertEqual(self.step(.52, 3), 'debounce')
        self.assertEqual(self.step(.54, 3), 'switch')
        for now in (1, 1.02, 1.04, 1.06):
            self.assertEqual(self.step(now, .3, blocks=8000), 'hold')

    def test_normal_release_keeps_cooldown(self):
        self.enable_guard()
        self.engine.gate = RollbackGate(self.skill)
        self.step(.02, 3)
        self.step(.04, 3)
        self.step(.40, .3, wakes=0, blocks=16000)
        self.assertEqual(self.step(.42, .3, wakes=0, blocks=16000), 'switch')
        self.assertEqual(self.step(.44, 3), 'debounce')
        self.assertEqual(self.step(.46, 3), 'cooldown')
        self.assertEqual(self.step(.68, 3), 'switch')

    def test_trial_uses_last_vote_before_preemption_and_resets_next_episode(self):
        self.skill = InterferenceSkill.for_arm('feasible', 2.5, 9000)
        self.engine = Engine(self.skill, RollbackGate(self.skill), DryRun())
        self.engine.actuator.apply('throughput')
        self.step(0, 2, wakes=0, blocks=16000)
        self.step(.02, 3, blocks=12000)
        self.assertEqual(self.step(.04, 3, blocks=8500), 'switch')
        self.step(.06, 3, blocks=12000)
        for now in (.40, .42, .44, .46):
            self.assertEqual(self.step(now, .3, blocks=8000), 'hold')
        self.step(.50, .3, wakes=0, blocks=16000)
        self.assertEqual(self.step(.52, .3, wakes=0, blocks=16000), 'switch')
        self.step(1, 3, blocks=8000)
        self.assertEqual(self.step(1.02, 3, blocks=9000), 'switch')
        for now in (1.4, 1.42, 1.44):
            self.step(now, .3, blocks=8000)
        self.assertEqual(self.step(1.46, .3, blocks=8000), 'switch')
        self.assertEqual(self.step(1.48, 3, blocks=8000), 'debounce')
        self.assertEqual(self.step(1.50, 3, blocks=8000), 'switch')

    def test_missing_entry_rate_still_allows_normal_release(self):
        self.skill = InterferenceSkill.for_arm('feasible', 2.5, 9000)
        self.engine = Engine(self.skill, RollbackGate(self.skill), DryRun())
        self.engine.actuator.apply('latency')
        for now in (0, .02, .04, .06):
            self.assertEqual(self.step(now, .3, blocks=8000), 'hold')
        self.step(.08, .3, wakes=0)
        self.assertEqual(self.step(.10, .3, wakes=0), 'switch')

    def test_protect_skips_even_feasible_trial_but_releases_when_quiet(self):
        self.skill = InterferenceSkill.for_arm('protect', 2.5, 9000)
        self.engine = Engine(self.skill, Gate(2, .25), DryRun())
        self.engine.actuator.apply('throughput')
        self.step(0, 2, wakes=0, blocks=16000)
        self.step(.02, 3, blocks=11000)
        self.assertEqual(self.step(.04, 3, blocks=11000), 'switch')
        for now in (.40, .42, .44, .46):
            self.assertEqual(self.step(now, .3, blocks=8000), 'hold')
        self.step(.50, .3, wakes=0, blocks=16000)
        self.assertEqual(self.step(.52, .3, wakes=0, blocks=16000), 'switch')
