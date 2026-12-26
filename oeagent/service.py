"""Choose a measured partial policy for a service latency objective."""
from dataclasses import dataclass
import math

from .core import Gate


class RollbackGate(Gate):
    """Allow a failed batch-progress trial to end after two service votes."""

    def __init__(self, skill):
        super().__init__(votes=2, cooldown=.25)
        self.skill = skill

    # 回退与普通优化的时效要求不同；先走常规投票，再判断是否需要放行冷却中的回退。
    def update(self, desired, active, now):
        action = super().update(desired, active, now)
        # Gate only returns cooldown once the consecutive votes are complete.
        if (action == 'cooldown' and active == 'throughput' and desired == 'latency'
                and self.skill.tried_release):
            return 'switch'
        return action


@dataclass(frozen=True)
class PolicyMeasurement:
    profile: str
    worst_p99_ms: float
    median_blocks_per_s: float


class ServiceSkill:
    api_version = 1

    def __init__(self, measurements):
        self.options = tuple(measurements)
        if len(self.options) != 2 or {m.profile for m in self.options} != {'throughput', 'latency'}:
            raise ValueError('need both calibrated profiles')
        for measure in self.options:
            for value in (measure.worst_p99_ms, measure.median_blocks_per_s):
                if not math.isfinite(value) or value <= 0:
                    raise ValueError('invalid calibration')
        self.target = None
        self.rejected = set()

    def set_target(self, target):
        if not math.isfinite(target) or target <= 0:
            raise ValueError('invalid P99 objective')
        if self.target != target:
            self.rejected.clear()
            self.target = target
        return self.preferred()

    # 先用实测最坏 P99 筛选能满足目标的策略，再比较候选，不能仅按平均性能选取。
    def preferred(self):
        target = self.target
        eligible = [m for m in self.options if m.worst_p99_ms <= target
                    and m.profile not in self.rejected]
        if eligible:
            best = max(eligible, key=lambda m: m.median_blocks_per_s)
            return best.profile, 'best measured batch rate within latency target'
        best = min(self.options, key=lambda m: m.worst_p99_ms)
        return best.profile, 'no eligible profile, lowest calibrated P99 as fallback'

    def decide(self, sample):
        data = sample.extras['service']
        active = data['active']
        target = data['target_ms']
        if active not in ('throughput', 'latency'):
            raise ValueError('service trial requires an active partial profile')
        preferred = self.set_target(target)
        p99 = data['p99_ms']
        wait = data['wait_fraction']
        if not (math.isfinite(p99) and p99 > 0 and 0 <= wait <= 1):
            return active, 'hold: incomplete application or runqueue measurements'
        if p99 > target:
            if wait < .01:
                return active, 'hold: insufficient evidence of CPU queueing'
            fastest = min(self.options, key=lambda m: m.worst_p99_ms)
            return fastest.profile, 'P99 over target with CPU queueing'
        return preferred

    def confirmed(self, decision, data):
        # A single noisy window must not bypass the Engine's consecutive votes.
        if decision['action'] == 'switch' and data['p99_ms'] > data['target_ms']:
            self.rejected.add(decision['before'])


DYNAMIC_ARMS = ('adaptive', 'legacy', 'guarded', 'rollback', 'feasible', 'protect')
ROLLBACK_ARMS = ('rollback', 'feasible')


class InterferenceSkill:
    """Escalate on queue-backed latency, release when competing wakes subside."""
    api_version = 1

    @classmethod
    def for_arm(cls, arm, target_ms, batch_floor, *, old_record=False):
        trial_policy = {'feasible': 'feasible', 'protect': 'never'}.get(arm, 'always')
        return cls(target_ms, batch_floor, legacy=old_record or arm == 'legacy',
                   guarded=arm in ('guarded', 'protect', *ROLLBACK_ARMS), trial_policy=trial_policy)

    def __init__(self, target_ms, batch_floor, *, legacy=False, guarded=False, trial_policy='always'):
        if trial_policy not in ('always', 'feasible', 'never'):
            raise ValueError('invalid batch trial policy')
        if not all(math.isfinite(v) and v > 0 for v in (target_ms, batch_floor)):
            raise ValueError('invalid service or batch objective')
        self.target = target_ms
        self.floor = batch_floor
        self.legacy = legacy
        self.guarded = guarded
        self.trial_policy = trial_policy
        self.entry_rate = None
        self.queued_late = 0
        self.competing = False
        self.tried_release = False
        self.low_progress = 0
        self.baseline = None
        self.recovered = False

    def decide(self, sample):
        data = sample.extras['service']
        active = data['active']
        p99 = data['p99_ms']
        wait = data['wait_fraction']
        batch = data['blocks_per_s']
        wakes = data['other_wakes_per_s']
        previous_late = self.queued_late
        self.queued_late = 0
        if (not all(math.isfinite(v) and v >= 0 for v in (p99, wait, batch, wakes))
                or p99 == 0 or wait > 1):
            self.low_progress = 0
            return active, 'incomplete sample'
        # Proxy residence alone can exceed the budget even while Redis queues.
        # Only use the per-request residual when this is actually observed.
        external = False
        if not self.legacy and 'proxy_p99_ms' in data:
            proxy = data['proxy_p99_ms']
            residual = data.get('residual_p99_ms', math.nan)
            if not (0 <= proxy <= p99 and 0 < residual <= p99):
                self.low_progress = 0
                return active, 'incomplete proxy measurements'
            external = proxy > self.target
            if external:
                p99 = residual
        # A competitor can stay runnable and stop generating wake events.
        # Require the metered batch job to regain its pre-burst rate as well.
        if wakes >= 80:
            self.competing = True
        progress_dip = self.baseline is not None and batch < .9 * self.baseline
        quiet = wakes < 40
        if quiet and not self.competing and active == 'throughput' and batch > 0:
            self.baseline = batch if self.baseline is None else .9 * self.baseline + .1 * batch
        self.recovered = quiet and (self.baseline is None or batch >= .9 * self.baseline)
        self.low_progress = self.low_progress + 1 if batch < self.floor else 0
        if not self.legacy and self.recovered and active == 'throughput':
            self.competing = False
            self.tried_release = False
        if p99 > self.target:
            if wait < .01:
                return active, 'insufficient CPU queueing evidence'
            if self.guarded and active == 'throughput':
                # A short window can contain only one outlier. With no independent
                # sign of contention, wait two extra windows before voting.
                self.queued_late = previous_late + 1
                if wakes < 80 and not progress_dip and self.queued_late <= 2:
                    return active, 'await sustained queueing or competing work'
            # The last throughput vote before switching observes the same work
            # with preemption off. Never refresh this estimate while it is on.
            if active == 'throughput':
                self.entry_rate = batch
            return 'latency', 'late requests with service queueing'
        if active == 'latency' and p99 < .8 * self.target:
            if self.recovered and (self.competing or not self.legacy):
                return 'throughput', 'competing wakes subsided'
            if self.competing and self.low_progress >= 3 and not self.tried_release:
                if self.trial_policy == 'never':
                    return active, 'skip trial: protect service during contention'
                if self.trial_policy == 'feasible' and (self.entry_rate is None or self.entry_rate < self.floor):
                    return active, 'skip trial: batch floor unmet before preemption'
                return 'throughput', 'batch below floor with latency headroom'
        if external:
            return active, 'proxy residence exceeds target, residual within budget'
        return active, 'hold current wake policy'

    def confirmed(self, decision):
        if decision['action'] == 'switch' and decision['active'] == 'throughput':
            self.tried_release = not self.recovered
            if not self.tried_release:
                self.competing = False
