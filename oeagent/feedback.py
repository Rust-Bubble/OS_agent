"""Local application telemetry and verified, reversible progress trials."""
import json
import math
from pathlib import Path
import time
import tempfile

from .core import Gate


class FeedbackTool:
    name = 'application'
    api_version = 1

    def __init__(self, path, group, max_age_s):
        self.path = Path(path)
        self.group = Path(group)
        self.inode = self.group.stat().st_ino
        self.max_age_ns = int(max_age_s * 1e9)
        self.last_end = 0

    fields = ('requests', 'p99_ms', 'progress_per_s', 'wait_fraction')

    def valid(self, data):
        return (type(data.get('requests')) is int and data['requests'] > 0
                and all(type(data.get(k)) in (int, float) and 0 <= data[k] < math.inf for k in self.fields[1:])
                and data['p99_ms'] > 0 and data['wait_fraction'] <= 1)

    # 仅在身份、时间和指标均有效后推进窗口末端；重复读取不是一次新的应用观测。
    def read(self):
        if self.group.stat().st_ino != self.inode:
            raise RuntimeError('feedback cgroup was replaced')
        try:
            with self.path.open('rb') as stream:
                payload = stream.read(4097)
                if len(payload) > 4096:
                    return {'state': 'invalid'}
                data = json.loads(payload)
        except FileNotFoundError:
            return {'state': 'missing'}
        except (ValueError, UnicodeError):
            return {'state': 'invalid'}
        if not isinstance(data, dict) or type(data.get('cgroup_inode')) is not int or data['cgroup_inode'] != self.inode:
            return {'state': 'wrong_group'}
        start, end = data.get('start_ns'), data.get('end_ns')
        if not (type(start) is int and type(end) is int and 0 < start < end <= time.monotonic_ns() and self.valid(data)):
            return {'state': 'invalid'}
        if time.monotonic_ns() - end > self.max_age_ns:
            return {'state': 'stale'}
        if end == self.last_end:
            return {'state': 'duplicate'}
        if start < self.last_end:
            return {'state': 'overlap'}
        self.last_end = end
        return dict(state='fresh', start_ns=start, end_ns=end, **{k: data[k] for k in self.fields})

    def close(self):
        pass


class BacklogTool(FeedbackTool):
    """Independent of completed request windows, including during a stall."""
    name = 'backlog'
    fields = ('pending', 'oldest_ns', 'wait_fraction')

    def valid(self, data):
        count, age, wait = (data.get(k) for k in self.fields)
        return (type(count) is int and count >= 0 and type(age) is int and 0 <= age <= data['end_ns']
                and (count > 0 or age == 0) and type(wait) in (int, float) and 0 <= wait <= 1)


class BacklogGuard:
    """Track overload and recovery separately from normal application votes."""
    def __init__(self):
        self.draining = False
        self.clear = 0
        self.alarm = False

    # 即使没有请求完成，未完成请求的等待时间仍能揭示积压；解除保护需连续恢复，不能只看一个低值。
    def decide(self, observation, active, changed_ns, target_ms):
        self.alarm = False
        if observation['state'] != 'fresh' or observation['start_ns'] < changed_ns:
            if observation['state'] != 'duplicate':
                self.clear = 0
            if self.draining:
                return 'default', 'waiting for current backlog measurements'
            return None
        age_ms = observation['oldest_ns'] / 1e6
        if self.draining:
            self.clear = self.clear + 1 if age_ms <= target_ms else 0
            elapsed = observation['end_ns'] - changed_ns
            if self.clear < 3 or elapsed < 1_000_000_000:
                return 'default', 'drain pending requests on default scheduler'
            self.draining = False
            self.clear = 0
        if (active == 'latency' and observation['pending'] >= 2
                and age_ms >= max(10, 4 * target_ms) and observation['wait_fraction'] >= .25):
            self.alarm = True
            return 'default', 'backlog: delayed outstanding requests with CPU queueing'
        return None


class TrialMemory:
    """Keep the last verified failed trial for a user-selected workload and objectives."""
    def __init__(self, path, env, target, floor):
        self.path = Path(path)
        self.scope = dict(environment=env, target_ms=target, min_progress=floor)
        self.failure = None
        try:
            saved = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return
        if not isinstance(saved, dict) or saved.get('schema') != 'oeagent-trial-v1':
            raise ValueError('invalid trial memory')
        failure = saved.get('failure')
        if (not isinstance(failure, dict) or failure.get('profile') not in ('default', 'latency')
                or type(failure.get('created')) is not int
                or type(failure.get('progress')) not in (int, float)
                or not 0 <= failure['progress'] < math.inf):
            raise ValueError('invalid failed trial record')
        if saved.get('scope') == self.scope:
            self.failure = failure

    def matches(self, profile, progress):
        prior = self.failure
        return (prior is not None and prior['profile'] == profile
                and 0 <= time.time_ns() - prior['created'] < 3600 * 10**9
                and abs(progress - prior['progress']) <= .15 * prior['progress'])

    def remember(self, profile, progress):
        failure = dict(profile=profile, progress=progress, created=time.time_ns())
        record = dict(schema='oeagent-trial-v1', scope=self.scope, failure=failure)
        # The scx lease serializes controllers. Readers only see complete records.
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
            pending = Path(tmp.name)
            try:
                tmp.write(json.dumps(record, allow_nan=False).encode())
                tmp.close()
                pending.replace(self.path)
            finally:
                pending.unlink(missing_ok=True)
        self.failure = failure


class FeedbackGate(Gate):
    """Polling faster than the producer must not add or erase votes."""
    def __init__(self, skill, votes, cooldown):
        super().__init__(votes, cooldown)
        self.skill = skill
        self.alarms = 0

    # 轮询同一窗口不增加也不清空普通选票；积压告警另行计数，不能混作正常反馈。
    def update(self, desired, active, now):
        guard = self.skill.guard
        if guard and guard.alarm:
            self.candidate, self.count = None, 0
            self.alarms += 1
            if self.alarms < self.votes:
                return 'debounce'
            self.alarms = 0
            return 'switch'
        self.alarms = 0
        if self.skill.duplicate:
            return 'hold'
        action = super().update(desired, active, now)
        if action == 'cooldown' and desired == self.skill.previous:
            return 'switch'
        return action


class FeedbackSkill:
    api_version = 1

    def __init__(self, fallback, target_ms, min_progress, memory=None, transfer=None, guard=None):
        if not all(math.isfinite(x) and x > 0 for x in (target_ms, min_progress)):
            raise ValueError('feedback objectives must be positive and finite')
        self.memory = memory
        self.transfer = transfer
        self.guard = guard
        self.assessment = None
        self.failures = 0
        self.fallback = fallback
        self.target = target_ms
        self.floor = min_progress
        self.active = 'default'
        self.changed_ns = 0
        self.previous = None
        self.improved = 0
        self.blocked = False
        self.healthy = 0
        self.duplicate = False
        self.baseline = 0
        self.trial = False
        self.origin = 'application'

    # 跨越策略切换的窗口混有两个策略的效果，不用于验证试探；观测中断时优先撤回未验证的试探。
    def decide(self, sample):
        self.assessment = None
        report = sample.extras['application']
        self.origin = 'application'
        self.duplicate = report['state'] == 'duplicate'
        self.trial = False
        if self.guard:
            decision = self.guard.decide(sample.extras['backlog'], self.active, self.changed_ns, self.target)
            if decision:
                self.origin = 'backlog'
                self.duplicate = False
                self.healthy = 0
                return decision
        if self.duplicate:
            return self.active, 'await another application window'
        if report['state'] != 'fresh':
            self.healthy = 0
            self.failures = 0
            self.improved = 0
            if self.previous is not None:
                return self.previous, 'rollback: application observations interrupted'
            result = self.fallback.decide(sample)
            self.origin = getattr(self.fallback, 'origin', 'rules')
            return result
        if report['start_ns'] < self.changed_ns:
            return self.active, 'ignore window spanning policy switch'
        late = report['p99_ms'] > self.target
        progress = report['progress_per_s']
        slow = progress < self.floor
        self.healthy = self.healthy + 1 if not late and not slow else 0
        if self.healthy >= 3:
            self.blocked = False
        if self.previous is not None:
            if late or (slow and (not progress or progress < self.baseline * 1.03)):
                self.improved = 0
                self.failures += 1
                return self.previous, 'rollback: latency or progress objective missed'
            self.failures = 0
            self.improved += 1
            if self.improved < 2:
                return self.active, 'confirm progress gain in another window'
            self.previous = None
            return self.active, 'verified progress gain within latency target'
        if late:
            if report['wait_fraction'] >= .01:
                return 'latency', 'application P99 missed with CPU queueing'
            return self.active, 'application late without CPU queueing'
        if slow and self.active != 'throughput' and report['p99_ms'] < .8 * self.target:
            if self.blocked:
                return self.active, 'skip previously unsuccessful progress trial'
            if self.memory and self.memory.matches(self.active, progress):
                self.origin = 'application_memory'
                return self.active, 'skip comparable failed progress trial'
            if self.transfer and self.active == 'latency':
                self.assessment = self.transfer.assess(sample, self.floor, self.target)
                if self.assessment and self.assessment['veto']:
                    self.origin = 'transfer'
                    return self.active, 'skip trial: comparable runs exceeded latency target'
            self.baseline = progress
            self.trial = True
            return 'throughput', 'trial: application progress below floor'
        return self.active, 'keep measured application policy'

    def confirmed(self, decision, now_ns):
        if decision['action'] != 'switch':
            return
        self.changed_ns = now_ns
        self.improved = 0
        self.active = decision['active']
        self.healthy = 0
        if self.guard and self.guard.alarm:
            self.guard.draining = True
            self.blocked = True
        if self.previous is not None:
            if self.memory and self.failures >= 2:
                self.memory.remember(self.previous, self.baseline)
            self.failures = 0
            self.previous = None
            self.blocked = True
        elif self.trial:
            self.previous = decision['before']
