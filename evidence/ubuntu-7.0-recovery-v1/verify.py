"""Rebuild outstanding requests and replay the HTTP recovery experiments offline."""
from bisect import bisect_right
import csv
import gzip
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[1]
CROSS = ROOT.parent / 'ubuntu-7.0-cross-app-v1'
sys.path.insert(0, str(CROSS))
from verify import measurements, read, replay, require
from oeagent.feedback import BacklogGuard
from oeagent.transfer import TrialIndex


def check_batch(folder, environment, names):
    log = (folder / 'run.log').read_text().splitlines()
    require(log[-1] == 'DONE', folder)
    require([s[6:] for s in log if s.startswith('START ')] == names, folder)
    require([s[3:] for s in log if s.startswith('OK ')] == names, folder)
    manifest = (folder / 'inputs.sha256').read_bytes()
    require(manifest == (ROOT / 'inputs.sha256').read_bytes(), folder)
    entries = [line.split() for line in manifest.decode().splitlines()]
    require(len(entries) == 19, folder)
    for digest, name in entries:
        require(f'{name}: OK' in log, name)
        if name.startswith('extensions/'):
            require(digest in environment['hashes'], name)
            continue
        source = CROSS / 'redis.json' if name == '../cross-app-v1/redis.json' else PROJECT / name
        if name == 'oeagent/__main__.py':
            source = ROOT / 'source' / name
        require(hashlib.sha256(source.read_bytes()).hexdigest() == digest, source)


def queue_history(path, info):
    finish = read(path / 'finish.json')
    base = finish['base_ns']
    sent, replies = [], []
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        for row in csv.DictReader(trace):
            sent.append(base + int(row['sent_ns']))
            replies.append(base + int(row['reply_ns']))
    require(sent == sorted(sent) and replies == sorted(replies), path)
    start, _, wait = finish['checkpoints'][0][:3]
    history = {}
    for line in (path / 'backlog.jsonl').read_bytes().splitlines():
        row = json.loads(line)
        report = row['report']
        end = report['end_ns']
        require(end - start >= 20_000_000 and row['wait_start'] == wait <= row['wait_end'], path)
        received = bisect_right(replies, end)
        pending = bisect_right(sent, end) - received
        age = end - sent[received] if pending else 0
        fraction = min(1., (row['wait_end'] - wait) / (end - start))
        expected = dict(start_ns=start, end_ns=end, pending=pending, oldest_ns=age, wait_fraction=fraction)
        require(report == dict(expected, cgroup_inode=info['cgroup_inode']), path)
        history[end] = dict(expected, state='fresh')
        start, wait = end, row['wait_end']
    require(base + 11_900_000_000 <= start <= finish['checkpoints'][-1][0], path)
    return history, base, sent, replies


def check_recovery(path, info):
    history, base, sent, replies = queue_history(path, info)
    events = list(map(json.loads, (path / 'agent.jsonl').read_bytes().splitlines()))[1:-1]
    protect = info['args']['backlog'] == 'protect'
    previous = 0
    actions = []
    for i, event in enumerate(events):
        extras = event['sample']['extras']
        require(('backlog' in extras) == protect, path)
        if not protect:
            continue
        report = extras['backlog']
        if report['state'] == 'fresh':
            end = report['end_ns']
            require(previous < end <= event['verified_ns'] and history[end] == report, path)
            previous = end
        if event['decision_source'] != 'backlog' or event['action'] != 'switch':
            continue
        switch = event['verified_ns']
        require(event['before'] == 'latency' and event['active'] == 'default' and event['trial_blocked'], path)
        after = events[i+1:]
        release = next(e for e in after if e['decision_source'] != 'backlog')
        resume = next(e for e in after if e['action'] == 'switch')
        require(resume['active'] == 'latency' and switch + 10**9 <= release['verified_ns'] <= resume['verified_ns'], path)
        first = next(end for end, q in history.items() if end >= switch and not q['pending'])
        observed = next(e['verified_ns'] for e in after if e['sample']['extras']['backlog'].get('pending') == 0)
        outstanding = bisect_right(sent, switch) - bisect_right(replies, switch)
        actions.append([path.name, round((switch-base)/1e9, 3), extras['application']['state'],
                        report['pending'], round(report['oldest_ns']/1e6, 2), outstanding,
                        *[round((t-switch)/1e6, 1) for t in (first, observed, release['verified_ns'], resume['verified_ns'])]])
    require(not protect or previous > 0, path)
    return actions, len(history), max(q['oldest_ns'] for q in history.values()) / 1e6


def check_run(path, environment):
    info = read(path / 'environment.json')
    args = info['args']
    _, mode, seed = path.name.split('-')
    feedback = mode != 'default'
    expected = dict(cpu=0, client_cpu=2, workers=2, service='http', rate=3500, seconds=12, warmup=2,
                    phase_seconds=4, sample_hz=5, target_ms=2.5, seed=int(seed), feedback_memory=None,
                    min_progress=13500 if seed == '20202' else 10500, arm='feedback' if feedback else 'default',
                    backlog=mode if feedback else 'observe')
    require(all(args[k] == v for k, v in expected.items()), path)
    require(info['environment']['kernel'] == environment['kernel'] and info['environment']['sched_ext_state'] == 'disabled', path)
    cmd = info['cmd']
    require('--offline' in cmd and not (path / 'agent.stderr').read_bytes(), path)
    require(('--backlog' in cmd) == (mode == 'protect'), path)
    require(('--feedback' in cmd) == ('--transfer' in cmd) == bool(args['transfer']) == feedback, path)
    index = None
    if feedback:
        prior = path / 'transfer.json'
        require(prior.read_bytes() == (CROSS / 'redis.json').read_bytes(), path)
        index = TrialIndex(prior, environment)
    reports, stats = measurements(path, info)
    guard = BacklogGuard() if mode == 'protect' else None
    replay(path, args, index, reports, guard=guard)
    actions, windows, oldest = check_recovery(path, info)
    print(path.name, *stats, windows, round(oldest, 2), len(actions))
    return actions


if __name__ == '__main__':
    batches = {
        ROOT: [('a', 20202, 'protect observe default'), ('b', 20202, 'observe protect'),
               ('new', 20301, 'default observe protect'), ('new', 20302, 'protect default observe'),
               ('new', 20304, 'observe protect default')],
        ROOT / 'repeat': [('c', 20202, 'observe protect'), ('d', 20202, 'protect observe'),
                          ('repeat', 20301, 'protect observe'), ('repeat', 20304, 'observe protect')],
    }
    environment = read(CROSS / 'redis.json')['environment']
    print('run p99_ms progress late missed_seconds windows max_age_ms switches_to_default')
    count = 0
    actions = []
    for folder, batch in batches.items():
        names = [f'{prefix}-{mode}-{seed}' for prefix, seed, modes in batch for mode in modes.split()]
        check_batch(folder, environment, names)
        for name in names:
            actions.extend(check_run(folder / name, environment))
            count += 1
    print('run switch_s app pending age_ms pending_at_readback first_zero_ms agent_zero_ms release_ms resume_ms')
    for action in actions:
        print(*action)
    print(count, 'runs,', count * 42000, 'requests,', len(actions), 'recoveries verified')
