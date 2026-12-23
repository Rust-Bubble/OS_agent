"""Offline audit of paired measurements, including all ticks and kernel transitions."""
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parent


def check(ok, label):
    if not ok:
        raise ValueError(label)


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_files(folder):
    for line in (folder / 'records.sha256').read_text().splitlines():
        expected, name = line.split()
        check(digest(folder / name) == expected, name)
    for line in (folder / 'inputs.sha256').read_text().splitlines():
        expected, name = line.split()
        src = ROOT / 'source' / name
        if folder.name == 'pilot' and name != 'experiments/paired.py':
            src = ROOT.parent / 'ubuntu-7.0-goal-v2/source' / name
        if folder.name == 'validation' and name == 'oeagent/__main__.py':
            src = folder / name
        if folder.name == 'validation' and name == 'experiments/goal_trial.py':
            src = ROOT.parent / 'ubuntu-7.0-goal-v2/source' / name
        check(digest(src) == expected, name)
    check(digest(folder / 'results/prior.json') == digest(
        ROOT.parent / 'ubuntu-7.0-experience-v1/confirm/experience.json'), 'prior changed')


def planned(argv):
    seed = int(argv[argv.index('--seed') + 1])
    repeat = int(argv[argv.index('--repeat') + 1])
    arms = argv[argv.index('--arms') + 1:argv.index('--case')]
    cases = [list(map(int, argv[i+1:i+5])) for i, value in enumerate(argv) if value == '--case']
    rng = random.Random(seed)
    order = []
    for i in range(repeat):
        for j in rng.sample(range(len(cases)), len(cases)):
            for arm in rng.sample(arms, len(arms)):
                order.append([f'{i}-{j}-{arm}', arm, cases[j]])
    return order


def verify_agent(folder, name, data):
    arm = data['arm']
    start, end = data['seq']
    samples = data['trace']
    check(samples and all(samples[i][0] < samples[i+1][0] for i in range(len(samples)-1)), name)
    if arm == 'native':
        check(not data['cmd'] and start == end and not data['before'] and not data['after'], name)
        check(all(n == 0 and not ops for _, n, ops in samples), name)
        return dict(cpu=0., peak=0., switches=0, sources={})
    cmd = data['cmd']
    check('--offline' in cmd and 'scx' in cmd and 'run' in cmd, name)
    check(('--experience' in cmd) == (arm in ('memory', 'lean', 'adaptive')), name)
    mode = cmd[cmd.index('--sampling')+1] if '--sampling' in cmd else 'standard'
    check(mode == (arm if arm in ('lean', 'adaptive') else 'standard'), name)
    fixed = cmd[cmd.index('--fixed')+1] if '--fixed' in cmd else None
    check(fixed == (arm if arm in ('latency', 'throughput') else None), name)
    events = [json.loads(line) for line in (folder / (name + '.jsonl')).read_text(encoding='utf-8').splitlines()]
    check(events[0]['event'] == 'ready' and events[-1]['event'] == 'interrupted', name)
    check(not (folder / (name + '.stderr')).stat().st_size, name)
    seen = {ops for _, n, ops in samples if n == len(data['rows'])}
    cfg = read(ROOT / 'source/configs/partial.json')
    from oeagent.core import Gate, LoadSkill, Sample
    from oeagent.experience import ExperienceSkill
    from oeagent.sampling import WakeSkill
    skill = LoadSkill(cfg['thresholds'])
    if '--experience' in cmd:
        skill = ExperienceSkill(skill, read(folder / 'prior.json')['pairs'], 2)
    if mode == 'adaptive':
        skill = WakeSkill(skill)
    gate = Gate(cfg['stable_samples'], cfg['cooldown_s'])
    active = fixed or 'default'
    sequence = start + int(bool(fixed))
    switches = 0
    sources = Counter()
    for event in events[1:-1]:
        check(event['event'] == 'sample' and event['backend'] == 'scx' and event['source'] == 'live', name)
        check(event['before'] == active, name)
        if fixed:
            desired, source = fixed, 'fixed'
        else:
            desired, reason = skill.decide(Sample(**event['sample']))
            check(event['reason'] == reason, name)
            source = getattr(skill, 'origin', 'rules')
        check(desired == event['desired'] and source == event['decision_source'], name)
        check(gate.update(desired, active, event['t']) == event['action'], name)
        if event['action'] == 'switch':
            gate.committed(event['t'])
            active = event['desired']
            switches += 1
            sequence += int(active != 'default')
        ops = '' if active == 'default' else 'oe_' + active
        check(event['active'] == active and event['enable_seq'] == sequence, name)
        check(event['kernel_ops'] == ops and (not ops or ops in seen), name)
        sources[event['decision_source']] += 1
        if event['decision_source'] == 'thread_wake':
            check(arm == 'adaptive' and event['desired'] == 'latency' and
                  event['sample']['extras']['light_wakers'] > 0, name)
    check(sources and sequence == end, name)
    a, b = data['before'], data['after']
    cpu = 100 * (b['cpu_ns'] - a['cpu_ns']) / (b['at'] - a['at'])
    check(0 < cpu <= 100 and b['peak_kib'] > 0, name)
    return dict(cpu=cpu, peak=b['peak_kib']/1024, switches=switches, sources=dict(sources))


def measurements(folder, name, data):
    workers, seconds, period, delay = data['case']
    rows = data['rows']
    check(len(set(r['pid'] for r in rows)) == len(rows) == workers + bool(period), name)
    check(all(r['policy'] == (0 if data['arm'] == 'native' else 7) for r in rows), name)
    check(all(0 <= r['started'] - data['start'] < 100_000_000 for r in rows), name)
    compute = [r for r in rows if 'blocks' in r]
    check(sorted(r['cpu'] for r in compute) == sorted(i % 2 for i in range(workers)), name)
    check(all(r['blocks'] > 0 for r in compute), name)
    rate = sum(r['blocks'] for r in compute) / seconds
    p99 = None
    ticks = []
    if period:
        timer, = [r for r in rows if 'wakes' in r]
        wakes = timer['wakes']
        check(timer['cpu'] == workers % 2 and sorted(wakes) == wakes, name)
        check(len(wakes) == (seconds * 1000 - delay) // period, name)
        ticks = sorted((t - (delay + i * period) * 10**6)/1e6 for i, t in enumerate(wakes, 1))
        check(ticks[0] >= 0, name)
        p99 = ticks[math.ceil(.99 * len(ticks))-1]
    return dict(rate=rate, p99=p99, ticks=len(ticks), **verify_agent(folder, name, data))


def compare(pairs, arm, reference):
    current = [pair[arm] for pair in pairs]
    baseline = [pair[reference] for pair in pairs]
    summary = {k: median(r[k] for r in current) for k in ('rate', 'cpu', 'peak')}
    summary['switches'] = sum(r['switches'] for r in current)
    for metric in ('p99', 'rate', 'cpu'):
        if not all(r[metric] for r in baseline):
            continue
        summary[metric] = median(r[metric] for r in current)
        gains = [100 * (a[metric] / b[metric] - 1) * (1 if metric == 'rate' else -1)
                 for a, b in zip(current, baseline)]
        summary[metric+'_gain'] = [median(gains), min(gains), max(gains), sum(g > 0 for g in gains)]
    return summary


def verify(phase):
    sys.path.insert(0, str(ROOT / 'source'))
    folder = ROOT / phase
    verify_files(folder)
    results = folder / 'results'
    meta = read(results / 'plan.json')
    check(meta['order'] == planned(meta['argv']), phase)
    check(meta['env'] == read(results / 'prior.json')['environment'], phase)
    check(meta['host']['sched_ext_state'] == 'disabled', phase)
    seq = meta['seq']
    groups = defaultdict(lambda: defaultdict(dict))
    ticks = 0
    for name, arm, case in meta['order']:
        data = read(results / (name + '.json'))
        check(data['arm'] == arm and data['case'] == case and data['seq'][0] == seq, name)
        seq = data['seq'][1]
        metrics = measurements(results, name, data)
        ticks += metrics['ticks']
        groups[tuple(case)][name.split('-')[0]][arm] = metrics
    check(read(results / 'complete.json') == dict(count=len(meta['order']), seq=seq), phase)
    print(phase, len(meta['order']), 'runs,', ticks, 'ticks, seq', meta['seq'], seq)
    for case, rounds in sorted(groups.items()):
        pairs = list(rounds.values())
        print(case, len(pairs), 'pairs per comparison')
        for arm in sorted(pairs[0]):
            values = compare(pairs, arm, 'native')
            print(arm, ' '.join(f'{k}={v:.4f}' if not isinstance(v, list) else
                  f'{k}=' + '/'.join(f'{x:.2f}' for x in v) for k, v in values.items()))
    return groups


def acceptance():
    folder = ROOT / 'confirm'
    for line in (folder / 'accept.sha256').read_text().splitlines():
        expected, name = line.split()
        check(digest(folder / name) == expected, name)
    for line in (folder / 'release/inputs.sha256').read_text().splitlines():
        expected, name = line.split()
        root = folder / 'release' if name == 'experiments/goal_trial.py' else ROOT / 'source'
        check(digest(root / name) == expected, name)
    first = json.loads((folder / 'goals/unmet/agent.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    check(first['restored'] and first['assessment']['available'] == 2 and
          first['assessment']['status'] == 'unknown', 'incomplete first trial')
    check(read(folder / 'recheck/complete.json')['restored'], 'goal restoration')
    windows = 0
    for case, status in dict(observe='met', full='met', system='unknown', interrupt='unknown',
                             unmet='missed', resume='missed').items():
        path = folder / 'recheck' / case
        log = [json.loads(line) for line in (path / 'agent.jsonl').read_text(encoding='utf-8').splitlines()]
        check('WakeSkill' in log[0]['selected'] and 'RollingSensor' in log[0]['selected'], case)
        check(all('light_wakers' in row['sample']['extras'] for row in log[1:-1]), case)
        check(len(log) == {'resume': 15, 'unmet': 14}.get(case, 10), case)
        windows += len(log) - 2
        result = log[-1]
        check(result['assessment']['status'] == status, case)
        check(result['restored'] is (None if case == 'observe' else True), case)
        if case in ('interrupt', 'resume'):
            check(result['interruptions'] == 1 and result['rollbacks'], case)
        if case == 'resume':
            check(result['recoveries'] == 1, case)
    footprints = defaultdict(dict)
    for line in (folder / 'footprint.jsonl').read_text().splitlines():
        row = json.loads(line)
        footprints[row['index']][row['version']] = row['usage']['peak_kib'] / 1024
    check(len(footprints) == 5, 'footprint count')
    pairs = list(footprints.values())
    print(windows, 'goal samples, peak MiB before/after, median paired reduction (%)',
          median(p['validation'] for p in pairs), median(p['confirm'] for p in pairs),
          median(100*(1-p['confirm']/p['validation']) for p in pairs))


if __name__ == '__main__':
    for phase in sys.argv[1:] or ['pilot', 'validation', 'confirm']:
        groups = verify(phase)
        if phase == 'validation':
            pairs = [pair for rounds in groups.values() for pair in rounds.values()]
            for arm in ('lean', 'adaptive'):
                print(arm, 'vs memory, CPU reduction', compare(pairs, arm, 'memory')['cpu_gain'])
        if phase == 'confirm':
            acceptance()
