"""Bounded evidence for verified throughput trials of one application."""
import hashlib
import json
import math
from pathlib import Path
import tempfile
import time

HOUR = 3600 * 10**9
LIMIT = 64
RISK_WINDOW = HOUR // 4
SCHEMA = 'oeagent-learning-v1'


def validate_learning(args):
    if not args.learning:
        return
    if not args.feedback or args.feedback_memory:
        raise ValueError('--learning requires --feedback and replaces --feedback-memory')
    inputs = (args.feedback, args.backlog, args.experience, args.transfer, Path(args.config))
    if args.learning.resolve() in {p.resolve() for p in inputs if p}:
        raise ValueError('--learning needs a dedicated file for this application')


def comparable(old, new):
    return (old['profile'] == new['profile']
            and abs(new['progress'] - old['progress']) <= .20 * old['progress']
            and abs(new['wait'] - old['wait']) <= .15
            and abs(new['busy'] - old['busy']) <= .25
            and abs(new['delay'] - old['delay']) <= .20)


def valid(record):
    if not isinstance(record, dict) or set(record) - {'severe'} != {
            'scope', 'at_ns', 'gain', 'profile', 'progress', 'wait', 'busy', 'delay'}:
        return False
    if 'severe' in record and (record['severe'] is not True or record['gain'] is not False):
        return False
    if not all(type(record[k]) in (float, int) and 0 <= record[k] < math.inf
               for k in ('progress', 'wait', 'busy', 'delay')):
        return False
    return (isinstance(record['scope'], str) and len(record['scope']) == 64
            and type(record['at_ns']) is int and record['at_ns'] > 0
            and type(record['gain']) is bool and record['profile'] in ('default', 'latency')
            and max(record['busy'], record['wait']) <= 1 and 0 < record['delay'] <= .8)


class TrialHistory:
    def __init__(self, path, environment, target, floor):
        self.path = Path(path)
        scope = json.dumps([environment, float(target), float(floor)], sort_keys=True)
        self.scope = hashlib.sha256(scope.encode()).hexdigest()
        self.refresh()
        self.remaining = 2
        self.refill_ns = time.monotonic_ns()
        self.pending = None
        self.severe_windows = 0
        self.failed = []
        self.event = None

    def refresh(self):
        try:
            with self.path.open('rb') as stream:
                payload = stream.read(65537)
                if len(payload) > 65536:
                    raise ValueError('oversized learning file')
                data = json.loads(payload)
        except FileNotFoundError:
            if not self.path.parent.is_dir():
                raise ValueError('missing learning directory')
            self.records = []
            return
        if (not isinstance(data, dict) or data.get('schema') != SCHEMA
                or not isinstance(data.get('records'), list) or len(data['records']) > LIMIT
                or not all(map(valid, data['records']))):
            raise ValueError('invalid learning history')
        self.records = data['records']

    def save(self, gain):
        # The actuator lease serializes writers. Atomic replacement also protects observers.
        self.refresh()
        now = time.time_ns()
        records = [r for r in self.records if 0 <= now - r['at_ns'] < 6 * HOUR]
        records = records[-(LIMIT - 1):] + [dict(self.pending, scope=self.scope, at_ns=now, gain=gain)]
        payload = json.dumps(dict(schema=SCHEMA, records=records), allow_nan=False)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write(payload.encode())
                stream.close()
                pending.replace(self.path)
            finally:
                pending.unlink(missing_ok=True)
        self.records = records
        if not gain:
            self.failed = self.failed[-5:] + [records[-1]]
        self.pending = None

    def assess(self, context):
        # Leave room for later phases even when run is started with --samples 0.
        elapsed = time.monotonic_ns() - self.refill_ns
        minutes = elapsed // (60 * 10**9)
        if minutes:
            self.remaining = min(2, self.remaining + minutes)
            self.refill_ns += minutes * 60 * 10**9
        now = time.time_ns()
        weights = []
        recent_risk = False
        for record in reversed(self.records):
            age = now - record['at_ns']
            if (record['scope'] == self.scope and 0 <= age < 6 * HOUR
                    and comparable(record, context)):
                # A newer comparable outcome supersedes the short-term protection.
                if not weights:
                    recent_risk = record.get('severe', False) and age < RISK_WINDOW
                weight = 2 ** (-age / HOUR)
                weights.append(weight if record['gain'] else -weight)
                if len(weights) == 6:
                    break
        # A neutral prior shrinks sparse and contradictory evidence toward zero.
        score = sum(weights) / (1 + sum(map(abs, weights)))
        if any(0 <= now - r['at_ns'] < HOUR and comparable(r, context) for r in self.failed):
            mode = 'local_skip'
        elif recent_risk:
            mode = 'risk_skip'
        elif score <= -.6:
            mode = 'skip'
        elif score >= .6:
            mode = 'reuse'
        elif self.remaining:
            mode = 'explore'
        else:
            mode = 'budget'
        return dict(mode=mode, at_ns=now, matches=len(weights), confidence=round(abs(score), 6),
                    gains=sum(w > 0 for w in weights), remaining=self.remaining, context=context)

    def advise(self, skill, sample, desired, reason):
        self.event = None
        report = sample.extras['application']
        if self.pending and (skill.origin in ('recovery', 'backlog') or report['state'] not in ('fresh', 'duplicate')):
            self.pending = None
            self.event = dict(mode='discard', remaining=self.remaining)
        if self.pending and report['state'] == 'fresh' and report['start_ns'] >= skill.changed_ns:
            if report['p99_ms'] >= 2 * skill.target:
                self.severe_windows += 1
            else:
                self.severe_windows = 0
        if not skill.trial:
            return desired, reason
        context = dict(profile=skill.active, progress=report['progress_per_s'],
                       wait=report['wait_fraction'], busy=sample.busy,
                       delay=report['p99_ms'] / skill.target)
        self.event = self.assess(context)
        skill.origin = 'learning'
        mode = self.event['mode']
        if mode == 'risk_skip':
            skill.trial = False
            return skill.active, '近期同类试探连续两窗 P99 达目标两倍，暂缓重试'
        if mode in ('skip', 'local_skip', 'budget'):
            skill.trial = False
            reason = 'comparable trials failed' if mode != 'budget' else 'exploration budget exhausted'
            return skill.active, reason
        if mode == 'reuse':
            return desired, 'revalidate gains from comparable trials'
        return desired, reason

    def confirmed(self, skill, row):
        if row['action'] == 'observe':
            if self.event:
                row['learning'] = self.event
            return
        switched = row['action'] == 'switch'
        if switched and skill.trial and row['active'] == 'throughput':
            self.pending = self.event['context'].copy()
            self.severe_windows = 0
            if self.event['mode'] == 'explore':
                if self.remaining == 2:
                    self.refill_ns = time.monotonic_ns()
                self.remaining -= 1
            self.event.update(started=True, remaining=self.remaining)
        elif self.pending:
            gain = skill.previous is None and skill.improved >= 2 and row['active'] == 'throughput'
            failed = switched and row['active'] == skill.previous and skill.failures >= 2
            if gain or failed:
                self.event = dict(mode='record', gain=gain, remaining=self.remaining)
                if failed and self.severe_windows >= 2:
                    self.pending['severe'] = True
                    self.event['severe'] = True
                self.save(gain)
            elif switched:
                self.pending = None
                self.event = dict(mode='discard', remaining=self.remaining)
        if self.event:
            row['learning'] = self.event
