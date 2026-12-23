"""Audit staged protection with the frozen HTTP verifier and the matching learner."""
import hashlib
import importlib.util
from pathlib import Path
from statistics import median
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'ubuntu-7.0-stage3b'))
import verify as http


def check_hashes(manifest, base):
    for line in manifest.read_text().splitlines():
        digest, name = line.split()
        http.require(hashlib.sha256((base / name).read_bytes()).hexdigest() == digest, name)


def audit():
    check_hashes(HERE / 'changes.sha256', HERE)
    check_hashes(HERE / 'records.sha256', HERE)
    check_hashes(http.ROOT / 'inputs.sha256', http.SOURCE)
    spec = importlib.util.spec_from_file_location('risk_learning', HERE / 'candidate/oeagent/learning.py')
    candidate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(candidate)
    env = http.read(http.ROOT / 'results/latency-memory.json')['scope']['environment']
    log = (HERE / 'run.log').read_text().splitlines()
    seq = 753
    values = {'baseline': [], 'candidate': []}
    with tempfile.TemporaryDirectory() as temp:
        for index, seed in enumerate(range(31201, 31206)):
            arms = ('baseline', 'candidate') if seed % 2 else ('candidate', 'baseline')
            for position, arm in enumerate(arms):
                http.require(log[index*4+position*2] == f'{arm} {seed}', seed)
                folder = HERE / arm / 'results' / f'latency-{seed}-learn'
                info, done, reports = http.measure(folder, seed)
                http.require(seq == info['start'], folder)
                seq = done['end']
                learner = candidate.TrialHistory if arm == 'candidate' else http.TrialHistory
                with patch.object(http, 'TrialHistory', learner):
                    counts = http.replay(folder, info, done, reports, 'learn', env, Path(temp) / arm)
                risk = severe = 0
                windows = []
                for row in http.lines(folder / 'agent.jsonl'):
                    event = row.get('learning', {})
                    if row.get('measured') and row['before'] == 'throughput':
                        windows.append(row['measured']['p99_ms'])
                    if event.get('started'):
                        windows = []
                    if event.get('severe'):
                        http.require(row['rollback'] and len(windows) >= 2 and min(windows[-2:]) >= 5, folder)
                        severe += 1
                    if event.get('mode') == 'risk_skip':
                        http.require(row['action'] == 'hold' and row['stage'] == 'skip_trial', folder)
                        risk += 1
                values[arm].append((done['p99_ms'], done['blocks_per_s'], counts['trial'], counts['rollback']))
                print(seed, arm, round(done['p99_ms'], 3), round(done['blocks_per_s']), counts['trial'], counts['rollback'], severe, risk)
        for arm in values:
            http.require(http.read(Path(temp) / arm) == http.read(HERE / arm / 'results/latency-learn.json'), arm)
    http.require(log[-3:] == ['disabled', str(seq), 'DONE'], log[-3:])
    for arm, rows in values.items():
        p99, progress, trials, rollbacks = zip(*rows)
        print(arm, median(p99), median(progress), sum(trials), sum(rollbacks))
    for i in (0, 1):
        changes = [(new[i]/old[i]-1)*100 for old, new in zip(values['baseline'], values['candidate'])]
        print('paired %', [round(x, 2) for x in changes], 'median', round(median(changes), 2))
    print('10 HTTP runs, 210000 GETs verified', seq)


if __name__ == '__main__':
    audit()
