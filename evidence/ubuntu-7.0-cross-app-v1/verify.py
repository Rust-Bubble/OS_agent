"""Rebuild the Redis-only input and check HTTP timing, votes and scheduler readbacks."""
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[1]
sys.path.insert(0, str(PROJECT / 'experiments'))
from check_interference import check_episodes, p99
from freeze_trials import build, read
from oeagent.core import Gate, LoadSkill, PROFILES, Sample
from oeagent.feedback import FeedbackGate, FeedbackSkill
from oeagent.transfer import TrialIndex
from before.oeagent.transfer import TrialIndex as FirstIndex


def require(ok, path):
    if not ok:
        raise ValueError(f'inconsistent evidence: {path}')


def verify_input(folder, snapshot):
    require(read(folder / 'redis.json') == snapshot, folder)
    log = (folder / 'run.log').read_text().splitlines()
    require(log[-1] == 'DONE', folder)
    for line in (folder / 'inputs.sha256').read_text().splitlines():
        digest, name = line.split()
        require(f'{name}: OK' in log, name)
        if name.startswith('extensions/'):
            require(digest in snapshot['environment']['hashes'], name)
        elif name.endswith('redis.json'):
            require(hashlib.sha256((folder / 'redis.json').read_bytes()).hexdigest() == digest, name)
        else:
            source = ROOT / 'source' / name if name.endswith('.py') else PROJECT / name
            if name == 'oeagent/transfer.py' and folder == ROOT:
                source = ROOT / 'before' / name
            if name == 'experiments/redis_load.py' and folder == ROOT:
                source = ROOT / 'before/experiments/redis_load_http.py'
            require(hashlib.sha256(source.read_bytes()).hexdigest() == digest, source)


def measurements(path, info):
    args = info['args']
    done = read(path / 'complete.json')
    finish = read(path / 'finish.json')
    marks = finish['checkpoints']
    check_episodes(dict(args, period_us=4000, blocks=20), finish)
    delays = []
    send_lag = []
    wire = []
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        for i, row in enumerate(csv.DictReader(trace)):
            plan, sent, reply = (int(row[k]) for k in ('planned_ns', 'sent_ns', 'reply_ns'))
            require(plan == i * 10**9 // 3500 and plan <= sent <= reply, path)
            delays.append(reply - plan)
            send_lag.append(sent - plan)
            wire.append(reply - sent)
    require(done['restored'] and len(delays) == done['requests'] == 42000, path)
    require(p99(send_lag) == done['send_lag_p99_ms'] and p99(wire) == done['wire_p99_ms'], path)
    require(len(marks) == 61 and p99(delays) == done['p99_ms'], path)
    progress = (marks[-1][1] - marks[0][1]) * 1e9 / (marks[-1][0] - marks[0][0])
    require(math.isclose(progress, done['blocks_per_s']), path)
    reports = []
    for i, row in enumerate(map(json.loads, (path / 'reports.jsonl').read_bytes().splitlines()), 1):
        a, b = marks[i:i+2]
        expected = dict(start_ns=a[0], end_ns=b[0], requests=700,
                        p99_ms=p99(delays[i*700:(i+1)*700]),
                        progress_per_s=(b[1]-a[1])*1e9/(b[0]-a[0]),
                        wait_fraction=(b[2]-a[2])/(b[0]-a[0]))
        require(row['interval'] == i and row['report'] == dict(expected, cgroup_inode=info['cgroup_inode']), path)
        if args['arm'] in PROFILES:
            require(row['enabled'] == (args['arm'] != 'default'), path)
        reports.append(dict(expected, state='fresh'))
    require(len(reports) == 58, path)
    seconds = list(map(json.loads, (path / 'windows.jsonl').read_bytes().splitlines()))
    require(len(seconds) == 12, path)
    for i, record in enumerate(seconds):
        span = slice(i*3500, (i+1)*3500)
        require(record['second'] == i and record['p99_ms'] == p99(delays[span]), path)
        require(record['send_lag_p99_ms'] == p99(send_lag[span]) and record['wire_p99_ms'] == p99(wire[span]), path)
        require(record[args['service'] + '_wait_ns'] == marks[5*i+5][2] - marks[5*i][2], path)
    late = sum(d > args['target_ms'] * 1e6 for d in delays)
    missed = sum(row['p99_ms'] > args['target_ms'] for row in seconds)
    return reports, [round(done['p99_ms'], 4), round(progress), late, missed]


def replay(path, args, index, reports, guard=None):
    cfg = read(PROJECT / 'configs/partial.json')
    rules = LoadSkill(cfg['thresholds'])
    arm = args['arm']
    feedback = arm == 'feedback'
    skill = FeedbackSkill(rules, args['target_ms'], args['min_progress'], transfer=index, guard=guard)
    gate = FeedbackGate(skill, 2, 1) if feedback else Gate(2, 1)
    events = list(map(json.loads, (path / 'agent.jsonl').read_bytes().splitlines()))
    active = arm if arm in PROFILES else 'default'
    require(events[0]['event'] == 'ready' and events[0]['active'] == active, path)
    require(events[-1]['event'] == 'interrupted' and len(events) > 100, path)
    trials = rollbacks = accepted = veto = assessed = 0
    seen = []
    for event in events[1:-1]:
        require(event['event'] == 'sample' and event['source'] == 'live' and event['backend'] == 'scx', path)
        sample = Sample(**event['sample'])
        if feedback:
            report = sample.extras['application']
            if report['state'] == 'fresh':
                require(report['end_ns'] <= event['verified_ns'], path)
                seen.append(report)
            desired, reason = skill.decide(sample)
            require((reason, skill.origin, skill.assessment) == (event['reason'], event['decision_source'], event.get('transfer')), path)
            veto += skill.origin == 'transfer'
            assessed += skill.assessment is not None
            accepted += reason.startswith('verified progress')
        elif arm == 'rules':
            desired, _ = rules.decide(sample)
        else:
            desired = arm
        action = gate.update(desired, active, event['t'])
        require((active, desired, action) == (event['before'], event['desired'], event['action']), path)
        if action == 'switch':
            active = desired
            gate.committed(event['t'])
            trials += event['reason'].startswith('trial:')
            rollbacks += event['reason'].startswith('rollback:')
        ops = '' if active == 'default' else cfg['profiles'][active]['ops']
        require((active, ops) == (event['active'], event['kernel_ops']), path)
        if feedback:
            skill.confirmed(event, event['verified_ns'])
            require(skill.blocked == event['trial_blocked'], path)
    # A one-file publisher can overwrite a delayed report before the next poll.
    # Check every consumed window against the raw trace and account for misses.
    unobserved = 0
    if feedback:
        consumed = {r['end_ns'] for r in seen}
        require(len(consumed) == len(seen) > 0, path)
        require(seen == [r for r in reports if r['end_ns'] in consumed and r['wait_fraction'] <= 1], path)
        unobserved = len(reports) - len(seen)
    return [trials, rollbacks, accepted, assessed, veto, unobserved]


def verify(path, snapshot):
    info = read(path / 'environment.json')
    args = info['args']
    service, target, arm, seed = path.name.split('-')[-4:]
    expected = dict(cpu=0, client_cpu=2, workers=2, rate=3500, seconds=12, warmup=2,
                    phase_seconds=4, sample_hz=5, target_ms=float(target), min_progress=13500,
                    seed=int(seed), service=service, arm='feedback' if arm == 'transfer' else arm)
    require(all(args[k] == v for k,v in expected.items()) and not args['feedback_memory'], path)
    require('--offline' in info['cmd'] and not (path / 'agent.stderr').read_bytes(), path)
    require(('--transfer' in info['cmd']) == bool(args['transfer']) == (arm == 'transfer'), path)
    index = None
    if arm == 'transfer':
        prior = path / 'transfer.json'
        require(prior.read_bytes() == (ROOT / 'redis.json').read_bytes(), path)
        cls = FirstIndex if path.parent == ROOT else TrialIndex
        index = cls(prior, snapshot['environment'])
    reports, stats = measurements(path, info)
    print(path.name, *stats, *replay(path, args, index, reports))


def groups(folder, seed):
    if folder.name == 'repeat':
        for prefix in ('a', 'b'):
            for arm in ('feedback', 'transfer', 'rules', 'latency'):
                yield folder / f'{prefix}-http-2.5-{arm}-{seed}'
        yield folder / 'c-redis-2.5-rules-20205'
        return
    for offset in range(4):
        target = '2.5' if offset < 2 else '15'
        arms = ['feedback', 'transfer']
        if offset < 2:
            arms.extend(['default', 'rules', 'latency', 'throughput'])
        for arm in arms:
            yield folder / f'http-{target}-{arm}-{seed+offset}'
    if folder == ROOT:
        yield folder / 'redis-2.5-rules-20105'


if __name__ == '__main__':
    snapshot = build(ROOT.parent / 'ubuntu-7.0-application-v1')
    print('run p99_ms progress late missed_seconds trials rollbacks accepted assessed veto_windows unobserved')
    count = 0
    for folder, seed in [(ROOT, 20101), (ROOT / 'confirm', 20201), (ROOT / 'repeat', 20202)]:
        verify_input(folder, snapshot)
        for path in groups(folder, seed):
            verify(path, snapshot)
            count += 1
    print(count, 'runs,', count*42000, 'requests verified')
