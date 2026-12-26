"""Offline audit of the frozen HTTP experiment and the matching native series."""
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent / 'v2'
SOURCE = ROOT / 'source'
sys.path[:0] = [str(SOURCE), str(SOURCE / 'experiments')]
from oeagent.core import Sample
from oeagent.feedback import TrialMemory
from oeagent.learning import TrialHistory
from oeagent.policy import GoalFeedbackSkill
from redis_schedule import plan


def require(ok, where):
    if not ok:
        raise ValueError(str(where))


def read(path):
    return json.loads(path.read_bytes()) if path.exists() else None


def lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def p99(ns):
    return sorted(ns)[math.ceil(.99 * len(ns)) - 1] / 1e6


def measure(folder, seed):
    info = read(folder / 'environment.json')
    args = info['args']
    finish = read(folder / 'finish.json')
    done = read(folder / 'complete.json')
    checkpoints = finish['checkpoints']
    require(args['seed'] == seed and args['episodes'] == plan(2, 4000, 20, seed)[1:], folder)
    require(len(finish['episodes']) == 2 and len(checkpoints) == 31, folder)
    for expected, actual in zip(args['episodes'], finish['episodes']):
        require(actual['bursts'] == expected['bursts'] and actual['end_ns'] > actual['start_ns'] >=
                finish['base_ns'] + expected['offset_us'] * 1000, folder)
    delays, lag, wire = [], [], []
    with gzip.open(folder / 'windows.csv.gz', 'rt') as trace:
        for i, row in enumerate(csv.DictReader(trace)):
            planned, sent, reply = [int(row[k]) for k in ('planned_ns', 'sent_ns', 'reply_ns')]
            require(planned == i * 10**9 // 3500 and planned <= sent <= reply, folder)
            delays.append(reply - planned)
            lag.append(sent - planned)
            wire.append(reply - sent)
    require(done['restored'] and len(delays) == done['requests'] == 21000, folder)
    require(p99(delays) == done['p99_ms'] and p99(lag) == done['send_lag_p99_ms']
            and p99(wire) == done['wire_p99_ms'], folder)
    first, last = checkpoints[0], checkpoints[-1]
    rate = (last[1] - first[1]) * 1e9 / (last[0] - first[0])
    require(math.isclose(rate, done['blocks_per_s']), folder)
    seconds = lines(folder / 'windows.jsonl')
    require(len(seconds) == 6, folder)
    for i, sec in enumerate(seconds):
        require(sec['second'] == i and sec['p99_ms'] == p99(delays[i*3500:(i+1)*3500]), folder)
    reports = {}
    for i, event in enumerate(lines(folder / 'reports.jsonl'), 1):
        a, b = checkpoints[i:i+2]
        expected = dict(start_ns=a[0], end_ns=b[0], requests=700, p99_ms=p99(delays[i*700:(i+1)*700]),
                        progress_per_s=(b[1]-a[1])*1e9/(b[0]-a[0]), wait_fraction=(b[2]-a[2])/(b[0]-a[0]))
        require(event['interval'] == i and event['report'] == dict(expected, cgroup_inode=info['cgroup_inode']), folder)
        reports[b[0]] = dict(expected, state='fresh')
        if 'argv' not in info:
            require(not event['enabled'], folder)
    require(len(reports) == 28, folder)
    return info, done, reports


def replay(folder, info, done, reports, arm, env, history_path):
    args = info['args']
    target, floor = args['target_ms'], args['min_progress']
    expected = (2.5, 10500) if folder.name.startswith('latency-') else (15, 14000)
    require((target, floor) == expected and '--offline' in info['argv'], folder)
    events = lines(folder / 'agent.jsonl')
    header, result = events[0], events[-1]
    require(header['event'] == 'plan' and header['offline'] and header['cpus'] == [0]
            and header['inode'] == info['cgroup_inode'] and header['mode'] == 'apply', folder)
    require(result['event'] == 'result' and result['stopped'] and result['restored'], folder)
    history = read(folder / 'history.json')
    require(read(folder / 'prior.json') == read(history_path), folder)
    memory = TrialMemory(history_path, env, target, floor) if arm == 'memory' else None
    learner = TrialHistory(history_path, env, target, floor) if arm == 'learn' else None
    if learner:
        require(learner.scope == header['evidence']['learning_scope'], folder)
    skill = GoalFeedbackSkill(None, target, floor, memory, window_count=3, learning=learner)
    skill.changed_ns = result['started_ns']
    seq, verified, end = info['start'], skill.changed_ns, 0
    counts = Counter()
    votes = 0
    candidate = None
    for index, row in enumerate(events[1:-1]):
        require(row['index'] == index and row['verified_ns'] > verified and row['before'] == skill.active, folder)
        verified = row['verified_ns']
        sample = Sample(**row['sample'])
        report = sample.extras['application']
        if report['state'] == 'fresh':
            require(end <= report['start_ns'] < report['end_ns'] <= verified, folder)
            end = report['end_ns']
            require(report == reports[end], folder)
        event = row.get('learning', {})
        now = event.get('at_ns', 0)
        if memory and history:
            now = history['failure']['created']
        if learner and event.get('mode') == 'record':
            now = history['records'][len(learner.records)]['at_ns']
        with patch('time.time_ns', return_value=now):
            desired, reason = skill.decide(sample)
            require((desired, reason, skill.origin) == (row['desired'], row['reason'], row['decision_source']), (folder, index))
            if not skill.duplicate:
                votes = votes + 1 if desired == candidate else 1
                candidate = desired
                if desired == skill.active:
                    votes = 0
            if row['action'] == 'switch':
                require(not skill.duplicate and votes >= 2 and desired != skill.active and row['active'] == desired, folder)
                votes = 0
                counts['switch'] += 1
                seq += int(desired != 'default')
                counts['trial'] += int(skill.trial)
                counts['rollback'] += int(row['rollback'])
            else:
                require(row['active'] == skill.active, folder)
            copy = {k: v for k, v in row.items() if k != 'learning'}
            skill.confirmed(copy, verified)
            require(copy.get('learning') == row.get('learning'), (folder, index))
        require(skill.active == row['active'] and skill.blocked == row['trial_blocked'], folder)
        require(row['threads'] == 4 and row['enabled'] == (0 if skill.active == 'default' else 4), folder)
        require(row['enable_seq'] == seq and row['kernel_ops'] == ('' if skill.active == 'default' else 'oe_' + skill.active), folder)
        counts['accepted'] += int(reason.startswith('verified progress'))
        counts['reuse'] += int(event.get('mode') == 'reuse' and event.get('started', False))
        counts['skip'] += int(event.get('mode') == 'skip')
        counts['met'] += int(bool(row['measured']) and row['measured']['status'] == 'met')
    require(counts['switch'] == result['switches'] and counts['rollback'] == len(result['rollbacks']), folder)
    require(read(history_path) == history and seq == done['end'], folder)
    return counts


def main():
    for name, base in [('inputs.sha256', SOURCE), ('records.sha256', ROOT)]:
        for line in (ROOT / name).read_text().splitlines():
            digest, path = line.split()
            require(hashlib.sha256((base / path).read_bytes()).hexdigest() == digest, path)
    results = ROOT / 'results'
    summary = read(results / 'complete.json')
    seq = summary['initial']
    require(summary['restored'] and summary['pairs'] == 5 and summary['seed'] == 31101, summary)
    env = read(results / 'latency-memory.json')['scope']['environment']
    require(env['kernel'] == summary['kernel'] and env['cpus'] == [0], env)
    binaries = [line.split()[0] for line in (ROOT / 'binaries.sha256').read_text().splitlines()]
    require(env['hashes'] == [hashlib.sha256((SOURCE / 'configs/partial.json').read_bytes()).hexdigest()] + binaries, env)
    metrics = defaultdict(list)
    totals = defaultdict(Counter)
    arms = ['plain', 'memory', 'learn']
    with tempfile.TemporaryDirectory() as work:
        for i, seed in enumerate(range(31101, 31106)):
            for objective in ('latency', 'progress'):
                for arm in arms[i%3:] + arms[:i%3]:
                    folder = results / f'{objective}-{seed}-{arm}'
                    info, done, reports = measure(folder, seed)
                    require(info['start'] == seq, folder)
                    seq = done['end']
                    history_path = Path(work) / f'{objective}-{arm}.json'
                    counts = replay(folder, info, done, reports, arm, env, history_path)
                    metrics[objective, arm].append((done['p99_ms'], done['blocks_per_s']))
                    totals[objective, arm].update(counts)
                    print(folder.name, round(done['p99_ms'], 3), round(done['blocks_per_s']), dict(counts))
    require(seq == summary['final'] and read(ROOT / 'native/complete.json') == dict(initial=seq, final=seq), summary)
    native = []
    for seed in range(31101, 31106):
        info, done, reports = measure(ROOT / 'native' / str(seed), seed)
        require(info['start'] == done['end'] == seq, seed)
        native.append((done['p99_ms'], done['blocks_per_s']))
    for objective in ('latency', 'progress'):
        for arm in arms:
            paths = [results / f'{objective}-{seed}-{arm}' for seed in range(31101, 31106)]
            require(read(results / f'{objective}-{arm}.json') == read(paths[-1] / 'history.json'), arm)
            if objective == 'progress':
                for folder in paths:
                    switches = [r for r in lines(folder / 'agent.jsonl') if r.get('action') == 'switch']
                    require([(r['index'], r['active']) for r in switches] == [(12, 'throughput')], folder)
    print('native median P99 / progress', *[round(median(column), 3) for column in zip(*native)])
    for key, values in metrics.items():
        print(key, 'median P99 / progress', *[round(median(column), 3) for column in zip(*values)], dict(totals[key]))
    for objective in ('latency', 'progress'):
        for baseline in ('plain', 'memory', 'native'):
            reference = native if baseline == 'native' else metrics[objective, baseline]
            pairs = list(zip(metrics[objective, 'learn'], reference))
            changes = [(round((a[0]/b[0]-1)*100, 2), round((a[1]/b[1]-1)*100, 2)) for a,b in pairs]
            print(objective, baseline, 'paired P99 / progress %', changes)
    print('35 HTTP runs, 735000 GETs verified', summary)


if __name__ == '__main__':
    main()
