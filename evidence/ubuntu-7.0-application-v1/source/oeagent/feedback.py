"""Local application telemetry and verified, reversible progress trials."""
import json
import math
from pathlib import Path
import time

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

    def read(self):
        if self.group.stat().st_ino != self.inode:
            raise RuntimeError('feedback cgroup was replaced')
        try:
            with self.path.open('rb') as stream:
                data = json.loads(stream.read(4097))
        except FileNotFoundError:
            return {'state': 'missing'}
        except (ValueError, UnicodeError):
            return {'state': 'invalid'}
        fields = ('start_ns', 'end_ns', 'requests', 'p99_ms', 'progress_per_s', 'wait_fraction')
        if not isinstance(data, dict) or data.get('cgroup_inode') != self.inode:
            return {'state': 'wrong_group'}
        if not all(type(data.get(k)) is int and data[k] > 0 for k in fields[:3]):
            return {'state': 'invalid'}
        if not all(type(data.get(k)) in (int, float) and 0 <= data[k] < math.inf for k in fields[3:]):
            return {'state': 'invalid'}
        start, end = data['start_ns'], data['end_ns']
        if not start < end <= time.monotonic_ns() or data['wait_fraction'] > 1 or not data['p99_ms']:
            return {'state': 'invalid'}
        if time.monotonic_ns() - end > self.max_age_ns:
            return {'state': 'stale'}
        if end == self.last_end:
            return {'state': 'duplicate'}
        if start < self.last_end:
            return {'state': 'overlap'}
        self.last_end = end
        return dict(state='fresh', **{k: data[k] for k in fields})

    def close(self):
        pass


class FeedbackGate(Gate):
    """Polling faster than the producer must not add or erase votes."""
    def __init__(self, skill, votes, cooldown):
        super().__init__(votes, cooldown)
        self.skill = skill

    def update(self, desired, active, now):
        if self.skill.duplicate:
            return 'hold'
        action = super().update(desired, active, now)
        if action == 'cooldown' and desired == self.skill.previous:
            return 'switch'
        return action


class FeedbackSkill:
    api_version = 1

    def __init__(self, fallback, target_ms, min_progress):
        if not all(math.isfinite(x) and x > 0 for x in (target_ms, min_progress)):
            raise ValueError('feedback objectives must be positive and finite')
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

    def decide(self, sample):
        report = sample.extras['application']
        self.origin = 'application'
        self.duplicate = report['state'] == 'duplicate'
        self.trial = False
        if self.duplicate:
            return self.active, 'await another application window'
        if report['state'] != 'fresh':
            self.healthy = 0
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
                return self.previous, 'rollback: latency or progress objective missed'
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
        if self.previous is not None:
            self.previous = None
            self.blocked = True
        elif self.trial:
            self.previous = decision['before']
