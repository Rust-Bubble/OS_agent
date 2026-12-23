"""Recompute the paired comparisons from the archived per-request traces."""
import gzip
import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / 'experiments'))
from check_interference import check_run


def compare(seeds, arms, floor):
    groups = {arm: [] for arm in arms}
    for seed in seeds:
        reference = None
        for arm in arms:
            path = ROOT / f'{arm}-{seed}'
            info = json.loads((path / 'environment.json').read_bytes())
            args = info['args']
            expected = 'guarded' if arm in ('before', 'after') else arm
            if args['seed'] != seed or args['arm'] != expected or args['batch_floor'] != floor:
                raise ValueError(f'wrong workload in {path}')
            settings = {k: v for k, v in args.items() if k not in ('arm', 'out')}
            hashes = info['sha256'].copy()
            if arm in ('before', 'after'):
                del hashes['experiments/redis_interference.py']
            signature = (settings, hashes, info['redis'], info['environment']['kernel'])
            if reference is not None and signature != reference:
                raise ValueError(f'unpaired inputs for {seed}')
            reference = signature
            groups[arm].append(check_run(path))
    for arm, rows in groups.items():
        trials = [t for row in rows for t in row['batch_trials']]
        durations = [t['duration_ms'] for t in trials if t['recovered']]
        print(json.dumps(dict(
            arm=arm, floor=floor, runs=len(rows), requests=sum(r['requests'] for r in rows),
            p99_ms=median(r['p99_ms'] for r in rows),
            blocks_per_s=median(r['blocks_per_s'] for r in rows),
            cpu_pct=median(r['usage']['combined_cpu_pct'] for r in rows),
            late=sum(sum(r['late']) for r in rows), missed=sum(sum(r['missed']) for r in rows),
            below_floor=sum(r['below_floor'] for r in rows),
            outside=sum(r['outside_starts'] for r in rows), trials=len(trials),
            recovered=len(durations), recovery_ms=median(durations) if durations else None,
            trial_late=sum(t['late'] for t in trials), trial_requests=sum(t['requests'] for t in trials))))
    return groups


def missed_windows(rows):
    for row in rows:
        path = ROOT / row['run']
        args = json.loads((path / 'environment.json').read_bytes())['args']
        windows = list(map(json.loads, (path / 'windows.jsonl').read_bytes().splitlines()))
        if len(row['episodes']) != len(row['activation_ms']):
            raise ValueError(f'missing initial activation in {path}')
        onsets = [(ep['start_ms'], wait) for ep, wait in zip(row['episodes'], row['activation_ms'])]
        trials = [(t['start_ms'], t['duration_ms']) for t in row['batch_trials']]
        with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
            next(trace)
            for window in windows:
                requests = [tuple(map(int, next(trace).split(','))) for _ in range(args['rate'])]
                if window['p99_ms'] <= args['target_ms']:
                    continue
                late = [a / 1e6 for a, _, b in requests if b - a > args['target_ms'] * 1e6]
                print(json.dumps(dict(
                    run=row['run'], second=window['second'], late=len(late),
                    onset=sum(any(s <= t < s + d for s, d in onsets) for t in late),
                    trial=sum(any(s <= t < s + d for s, d in trials) for t in late))))


if __name__ == '__main__':
    compare(range(17501, 17505), ['before', 'after'], 9000)
    stress = compare(range(17601, 17605), ['default', 'target', 'guarded', 'rollback'], 12500)
    compare(range(17605, 17607), ['guarded', 'rollback'], 9000)
    missed_windows(stress['rollback'])
