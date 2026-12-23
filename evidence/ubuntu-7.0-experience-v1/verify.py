"""Replay measured decisions, recompute pair history and check the frozen inputs."""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
from oeagent import experience
from oeagent.core import Gate, LoadSkill, PROFILES, Sample


def require(ok, where):
    if not ok:
        raise ValueError(f'inconsistent evidence in {where}')


def read(path):
    return json.loads(path.read_bytes())


def selected(kind, records, legacy):
    choice = experience.choose(kind, records)
    if legacy and len(records) >= 3 and choice is None:
        return 'default'
    return choice[0] if choice else None


def verify(folder, history, env):
    legacy = folder.name != 'confirm'
    info = read(folder / 'environment.json')
    args = info['args']
    cfg = info['config']
    require(info['performance_evidence'] and info['cpus'] == env['cpus'] and
            info['environment']['kernel'] == env['kernel'] and
            info['config_sha256'] == env['hashes'][0], folder)
    arms = [*PROFILES, 'adaptive']
    if args['experience']:
        require(experience.read_history(folder / 'input.json', env) == history, folder)
        arms.append('learned')
    with (folder / 'raw.csv').open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    expected = {(str(i), scenario, arm) for i in range(args['repeat'])
                for scenario in ('compute', 'mixed') for arm in arms}
    pairs = defaultdict(dict)
    summary = read(folder / 'summary.json')
    for row in rows:
        rep, scenario, arm = row['repeat'], row['scenario'], row['arm']
        expected.remove((rep, scenario, arm))
        path = folder / f'{rep}-{scenario}-{arm}.jsonl'
        events = list(map(json.loads, path.read_bytes().splitlines()))
        samples = [event for event in events if event['event'] == 'sample']
        kind = experience.stable_context(samples, len(env['cpus']))
        require((kind or '') == row['context'] and events[0]['event'] == 'ready', path)
        rules = LoadSkill(cfg['thresholds'])
        skill = experience.ExperienceSkill(rules, history, len(env['cpus']))
        gate = Gate(cfg['stable_samples'], cfg['cooldown_s'])
        active = arm if arm in PROFILES else 'default'
        require(events[0]['active'] == active, path)
        hits = switches = 0
        ops = set()
        for event in samples:
            sample = Sample(**event['sample'])
            if arm == 'learned':
                desired, _ = skill.decide(sample)
                origin = skill.origin
                if legacy and origin == 'rules_uncertain':
                    # Earlier versions chose default when neither candidate had enough wins.
                    desired, origin = 'default', 'experience'
            elif arm == 'adaptive':
                desired, _ = rules.decide(sample)
                origin = 'rules'
            else:
                desired, origin = arm, 'fixed'
            action = gate.update(desired, active, event['t'])
            require((event['before'], event['desired'], event['decision_source'], event['action']) ==
                    (active, desired, origin, action), path)
            hits += origin == 'experience'
            if action == 'switch':
                gate.committed(event['t'])
                active = desired
                switches += 1
            kernel = cfg['profiles'][active]['ops'] if active != 'default' else ''
            require(event['active'] == active and event['kernel_ops'] == kernel, path)
            if kernel:
                ops.add(kernel)
        require(hits == int(row['experience_samples']) and switches == int(row['switches']), path)
        require(ops == set(filter(None, row['worker_ops'].split(','))), path)
        if arm in PROFILES and kind:
            pairs[rep, scenario][arm] = (kind, dict(blocks_per_s=float(row['blocks_per_s']),
                                                    p99_ms=float(row['p99_ms']) if row['p99_ms'] else None))
    require(not expected, folder)
    accepted = 0
    for values in pairs.values():
        kinds = {kind for kind, _ in values.values()}
        if set(values) != set(PROFILES) or len(kinds) != 1:
            continue
        kind = kinds.pop()
        pair = {arm: metrics for arm, (_, metrics) in values.items()}
        experience.validate(kind, pair)
        history[kind] = (history.get(kind, []) + [pair])[-experience.HISTORY:]
        accepted += 1
    require(accepted == summary['accepted_pairs'], folder)
    require(experience.read_history(folder / 'experience.json', env) == history, folder)
    for kind, records in history.items():
        recommendation = summary['next_choices'][kind]
        require(selected(kind, records, legacy) == (recommendation[0] if recommendation else None), folder)
    print(folder.name, len(rows), 'runs,', accepted, 'pairs')
    for scenario in ('compute', 'mixed'):
        for arm in arms:
            group = [row for row in rows if row['arm'] == arm and row['scenario'] == scenario]
            metrics = summary['results'][scenario][arm]
            for key, stats in metrics.items():
                require(median(float(row[key]) for row in group) == stats['median'], folder)
            print(scenario, arm, {k: round(v['median'], 4) for k, v in metrics.items()},
                  'switches', sum(int(row['switches']) for row in group))
    print('next', {kind: selected(kind, records, legacy) for kind, records in history.items()})


if __name__ == '__main__':
    environment = read(ROOT / 'train/experience.json')['environment']
    learned = {}
    for name in ('train', 'check'):
        verify(ROOT / name, learned, environment)
    # Both experiments start from the exact same seven rounds, with different seeds.
    for name in ('reuse', 'confirm'):
        verify(ROOT / name, learned.copy(), environment)
