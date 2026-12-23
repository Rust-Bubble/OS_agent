"""Replay observed Redis decisions and score the last preemption-off sample."""
import gzip
import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / 'experiments'))
from check_interference import check_run


def activation_cost(path, events, finish, target_ms):
    """Count late requests scheduled before the first verified preemption in each burst."""
    changes = [(e['verified_ns'], e['decision']['active']) for e in events
               if e['decision']['action'] == 'switch']
    intervals = []
    for episode in finish['episodes']:
        start, end = episode['start_ns'], episode['end_ns']
        active = next((mode for t, mode in reversed(changes) if t < start), 'throughput')
        if active == 'latency':
            continue
        first = next((t for t, mode in changes if start <= t < end and mode == 'latency'), None)
        if first is None:
            raise ValueError(f'missing activation in {path}')
        intervals.append((start - finish['base_ns'], first - finish['base_ns']))
    late = 0
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        next(trace)
        for line in trace:
            planned, _, reply = map(int, line.split(','))
            if reply - planned > target_ms * 1e6 and any(a <= planned < b for a, b in intervals):
                late += 1
    return [(b - a) / 1e6 for a, b in intervals], late


def trial_outcomes(path, result, floor, target_ms):
    events = list(map(json.loads, (path / 'actions.jsonl').read_bytes().splitlines()))
    finish = json.loads((path / 'complete.json').read_bytes())['finish']
    marks = finish['checkpoints']
    changes = [i for i, event in enumerate(events) if event['decision']['action'] == 'switch']
    trials = {t['start_ms']: t for t in result['batch_trials']}
    skipped = set()
    outcomes = []

    def progress(start, end):
        first, last = marks[start + 1], marks[end + 1]
        return (last[1] - first[1]) * 1e9 / (last[0] - first[0])

    for event in events:
        if event['decision']['reason'].startswith('skip trial:'):
            for index, episode in enumerate(finish['episodes']):
                if episode['start_ns'] <= event['verified_ns'] < episode['end_ns']:
                    skipped.add(index)

    for j, start in enumerate(changes):
        stamp = (events[start]['verified_ns'] - finish['base_ns']) / 1e6
        if stamp not in trials or not trials[stamp]['recovered']:
            continue
        entry, end = changes[j - 1], changes[j + 1]
        entry_rate = events[entry]['sample']['blocks_per_s']
        trial_rate = progress(start, end)
        width = end - start
        # Compare against adjacent windows only when both are fully under preemption.
        next_change = changes[j + 2] if j + 2 < len(changes) else len(events) - 1
        gain = None
        if entry <= start - width and end + width <= next_change:
            reference = (progress(start - width, start) + progress(end, end + width)) / 2
            gain = trial_rate - reference
        trial = trials[stamp]
        outcomes.append(dict(predicted=entry_rate >= floor, reached=trial_rate >= floor,
                             service_ok=trial['late'] * 100 <= trial['requests'],
                             rate=trial_rate, gain=gain))
    waits, onset_late = [], 0
    if result['arm'] in ('rollback', 'feasible', 'protect'):
        waits, onset_late = activation_cost(path, events, finish, target_ms)
    return outcomes, len(skipped), waits, onset_late


def summarize(folder, seeds, arms, floor):
    groups = {arm: [] for arm in arms}
    for seed in seeds:
        reference = None
        for arm in arms:
            path = folder / f'{arm}-{seed}'
            info = json.loads((path / 'environment.json').read_bytes())
            args = info['args']
            if (args['seed'], args['arm'], args['batch_floor']) != (seed, arm, floor):
                raise ValueError(f'wrong experiment in {path}')
            settings = {key: val for key, val in args.items() if key not in ('arm', 'out')}
            signature = settings, info['sha256'], info['redis'], info['environment']['kernel']
            if reference is not None and signature != reference:
                raise ValueError(f'unmatched settings for seed {seed}')
            reference = signature
            row = check_run(path)
            row['outcomes'], row['skipped'], row['waits'], row['onset_late'] = trial_outcomes(
                path, row, floor, args['target_ms'])
            groups[arm].append(row)

    for arm, rows in groups.items():
        trials = [t for row in rows for t in row['batch_trials']]
        scores = [t for row in rows for t in row['outcomes']]
        gains = [s['gain'] for s in scores if s['gain'] is not None]
        rates = [s['rate'] for s in scores]
        waits = [t for row in rows for t in row['waits']]
        print(json.dumps(dict(
            first_seed=seeds.start, arm=arm, floor=floor, requests=sum(r['requests'] for r in rows),
            p99_ms=median(r['p99_ms'] for r in rows), blocks_per_s=median(r['blocks_per_s'] for r in rows),
            cpu_pct=median(r['usage']['combined_cpu_pct'] for r in rows),
            late=sum(sum(r['late']) for r in rows), missed=sum(sum(r['missed']) for r in rows),
            below_floor=sum(r['below_floor'] for r in rows), outside=sum(r['outside_starts'] for r in rows),
            activations=len(waits), activation_ms=median(waits) if waits else None,
            onset_late=sum(r['onset_late'] for r in rows) if waits else None,
            skipped_episodes=sum(r['skipped'] for r in rows), trials=len(trials),
            trial_requests=sum(t['requests'] for t in trials), trial_late=sum(t['late'] for t in trials),
            recovered=len(scores), reached=sum(s['reached'] for s in scores),
            met_both=sum(s['reached'] and s['service_ok'] for s in scores),
            would_skip=sum(not s['predicted'] for s in scores),
            would_skip_reached=sum(not s['predicted'] and s['reached'] for s in scores),
            would_skip_both=sum(not s['predicted'] and s['reached'] and s['service_ok'] for s in scores),
            trial_rate=median(rates) if rates else None, matched=len(gains),
            median_gain=median(gains) if gains else None)))


if __name__ == '__main__':
    summarize(ROOT.parent / 'ubuntu-7.0-latency-v5', range(17601, 17605), ['rollback'], 12500)
    summarize(ROOT, range(17701, 17705), ['default', 'target', 'rollback', 'feasible'], 12500)
    summarize(ROOT, range(17705, 17709), ['rollback', 'feasible'], 11250)
    summarize(ROOT / 'control', range(17801, 17805), ['protect', 'feasible'], 12500)
    summarize(ROOT / 'control', range(17805, 17809), ['protect', 'feasible'], 11250)
