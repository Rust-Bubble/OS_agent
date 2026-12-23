"""Verify Redis progress, request timing, scheduling decisions and cross-run memory."""
import gzip
import json
import math
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / 'experiments'))
from check_interference import check_episodes, p99
from oeagent.core import Gate, LoadSkill, Sample, PROFILES
from oeagent.feedback import FeedbackGate, FeedbackSkill, TrialMemory


def read(path):
    return json.loads(path.read_bytes())


def require(ok, path):
    if not ok:
        raise ValueError(f'inconsistent evidence in {path}')


def verify(path, tmp):
    info = read(path / 'environment.json')
    args = info['args']
    arm = args['arm']
    label, seed = path.name.split('-')
    expected_arm = 'feedback' if label in ('train', 'memory') else label
    require(arm == expected_arm and args['seed'] == int(seed), path)
    require(bool(args.get('feedback_memory')) == (label in ('train', 'memory')), path)
    require((path / 'prior.json').exists() == (label == 'memory'), path)
    conditions = dict(cpu=0, client_cpu=2, workers=2, rate=3500, seconds=12, warmup=2,
                      phase_seconds=4, sample_hz=5, target_ms=2.5, min_progress=13500)
    require(all(args[k] == v for k, v in conditions.items()), path)
    done = read(path / 'complete.json')
    finish = read(path / 'finish.json')
    marks = finish['checkpoints']
    check_episodes(dict(args, period_us=4000, blocks=20), finish)
    rate = args['rate']
    width = rate // args['sample_hz']
    delays = []
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        require(next(trace).strip() == 'planned_ns,sent_ns,reply_ns', path)
        for i, line in enumerate(trace):
            plan, sent, reply = map(int, line.split(','))
            require(plan == i * 10**9 // rate and plan <= sent <= reply, path)
            delays.append(reply - plan)
    require(done['restored'] and len(delays) == done['requests'] == args['seconds'] * rate, path)
    require(p99(delays) == done['p99_ms'], path)
    progress = (marks[-1][1] - marks[0][1]) * 1e9 / (marks[-1][0] - marks[0][0])
    require(math.isclose(progress, done['blocks_per_s']), path)
    reports = {}
    for i, row in enumerate(map(json.loads, (path / 'reports.jsonl').read_bytes().splitlines()), 1):
        a, b = marks[i:i + 2]
        report = row['report']
        expected = dict(cgroup_inode=info['cgroup_inode'], start_ns=a[0], end_ns=b[0], requests=width,
                        p99_ms=p99(delays[i * width:(i + 1) * width]),
                        progress_per_s=(b[1] - a[1]) * 1e9 / (b[0] - a[0]),
                        wait_fraction=(b[2] - a[2]) / (b[0] - a[0]))
        require(row['interval'] == i and report == expected, path)
        if arm in PROFILES:
            require(row['enabled'] == (arm != 'default'), path)
        del expected['cgroup_inode']
        reports[b[0]] = dict(state='fresh', **expected)
    require(len(reports) == args['seconds'] * args['sample_hz'] - 2, path)
    cfg = read(ROOT.parents[1] / 'configs/partial.json')
    rules = LoadSkill(cfg['thresholds'])
    memory = None
    if args.get('feedback_memory'):
        output = read(path / 'memory.json')
        store = tmp / path.name
        if (path / 'prior.json').exists():
            prior = read(path / 'prior.json')
            require(prior == read(ROOT / 'transfer/train-19103/memory.json'), path)
            store.write_bytes((path / 'prior.json').read_bytes())
        memory = TrialMemory(store, output['scope']['environment'], args['target_ms'], args['min_progress'])
    skill = FeedbackSkill(rules, args['target_ms'], args['min_progress'], memory)
    gate = FeedbackGate(skill, 2, 1) if arm == 'feedback' else Gate(2, 1)
    active = arm if arm in PROFILES else 'default'
    trials = rollbacks = skipped = fresh = 0
    last_end = 0
    # Reproduce the initial one-hour validity period even when replayed later.
    clock = output['failure']['created'] if memory else 0
    events = list(map(json.loads, (path / 'agent.jsonl').read_bytes().splitlines()))
    require(events[0]['event'] == 'ready' and events[0]['active'] == active, path)
    require(events[-1]['event'] == 'interrupted' and len(events) > 2, path)
    with patch('oeagent.feedback.time.time_ns', return_value=clock):
        for event in events[1:-1]:
            require(event['event'] == 'sample' and event['backend'] == 'scx' and event['source'] == 'live', path)
            sample = Sample(**event['sample'])
            if arm == 'feedback':
                report = sample.extras['application']
                if report['state'] == 'fresh':
                    require(reports[report['end_ns']] == report and report['wait_fraction'] <= 1, path)
                    require(last_end <= report['start_ns'] < report['end_ns'] <= event['verified_ns'], path)
                    last_end = report['end_ns']
                    fresh += 1
                desired, reason = skill.decide(sample)
                require(reason == event['reason'] and skill.origin == event['decision_source'], path)
                skipped += skill.origin == 'application_memory'
            elif arm == 'rules':
                desired, _ = rules.decide(sample)
            else:
                desired = arm
            action = gate.update(desired, active, event['t'])
            require((event['before'], event['desired'], event['action']) == (active, desired, action), path)
            if action == 'switch':
                active = desired
                gate.committed(event['t'])
                trials += event['reason'].startswith('trial:')
                rollbacks += event['reason'].startswith('rollback:')
            ops = '' if active == 'default' else cfg['profiles'][active]['ops']
            require(event['active'] == active and event['kernel_ops'] == ops, path)
            if arm == 'feedback':
                skill.confirmed(event, event['verified_ns'])
                require(skill.blocked == event['trial_blocked'], path)
    if memory:
        require(read(store) == output, path)
    if arm == 'feedback':
        require(fresh == sum(r['wait_fraction'] <= 1 for r in reports.values()), path)
    late = sum(delay > args['target_ms'] * 1e6 for delay in delays)
    missed = sum(p99(delays[i:i + rate]) > args['target_ms'] for i in range(0, len(delays), rate))
    print(path.name, round(done['p99_ms'], 4), round(progress), late, missed, trials, rollbacks, skipped)
    return len(delays)


if __name__ == '__main__':
    paths = [ROOT / f'{arm}-{seed}' for seed in (19101, 19102)
             for arm in ('default', 'throughput', 'latency', 'rules', 'feedback')]
    paths.append(ROOT / 'transfer/train-19103')
    paths.extend(ROOT / 'transfer' / f'{arm}-{seed}' for seed in (19104, 19105)
                 for arm in ('feedback', 'memory', 'default', 'latency', 'rules'))
    print('run p99_ms progress late missed_seconds trials rollbacks skipped_windows')
    with tempfile.TemporaryDirectory() as folder:
        total = sum(verify(path, Path(folder)) for path in paths)
    print(len(paths), 'runs,', total, 'GETs verified')
