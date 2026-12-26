"""Freeze measured latency-to-throughput trials from the Redis application archive."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from oeagent.core import Sample
from oeagent.transfer import fingerprint


def read(path):
    return json.loads(path.read_bytes())


# 沿事件序列配对试探与后续观测；一个切换事件本身不能证明新策略有效。
def extract(events, floor, ops):
    trials = []
    pending = None
    for event in events:
        if event['event'] != 'sample':
            continue
        if event['kernel_ops'] != ops[event['active']]:
            raise ValueError('scheduler readback mismatch')
        sample = Sample(**event['sample'])
        report = sample.extras['application']
        if event['action'] == 'switch' and event['before'] == 'latency' and event['active'] == 'throughput':
            pending = None
            if event['reason'].startswith('trial:') and report['state'] == 'fresh':
                point = fingerprint(sample, floor)
                if point:
                    pending = dict(features=point, after_ms=[])
                    last_end = event['verified_ns']
            continue
        if pending is None or report['state'] == 'duplicate':
            continue
        if event['before'] != 'throughput' or report['state'] != 'fresh':
            pending = None
            continue
        if report['start_ns'] < last_end:
            continue
        if pending['after_ms'] and report['start_ns'] != last_end:
            pending = None
            continue
        last_end = report['end_ns']
        pending['after_ms'].append(report['p99_ms'])
        if len(pending['after_ms']) == 2:
            trials.append(pending)
            pending = None
        elif event['action'] == 'switch':
            pending = None
    return trials


def build(root):
    transfer = root / 'transfer'
    training = transfer / 'train-19103'
    env = read(training / 'memory.json')['scope']['environment']
    config = read(ROOT / 'configs/partial.json')
    ops = {key: config['profiles'][key]['ops'] for key in ('latency', 'throughput')}
    ops['default'] = ''
    runs = {}
    for folder in (root, transfer):
        hashes = {name: digest for digest, name in (line.split() for line in (folder / 'inputs.sha256').read_text().splitlines())}
        names = ('configs/partial.json', 'extensions/oe-scx', 'extensions/oe_latency.bpf.o', 'extensions/oe_throughput.bpf.o')
        if [hashes[key] for key in names] != env['hashes']:
            raise ValueError('inconsistent training binaries')
        for path in sorted(folder.glob('feedback-*')) + sorted(folder.glob('train-*')):
            info = read(path / 'environment.json')
            args = info['args']
            if (args['arm'] != 'feedback' or info['environment']['kernel'] != env['kernel']
                    or [args['cpu']] != env['cpus'] or not read(path / 'complete.json')['restored']):
                raise ValueError(f'incompatible measurements in {path}')
            key = str(args['seed'])
            events = map(json.loads, (path / 'agent.jsonl').read_bytes().splitlines())
            trials = extract(events, args['min_progress'], ops)
            if trials:
                runs.setdefault(key, []).extend(trials)
    return dict(schema='oeagent-risk-v1', environment=env, runs=runs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    snapshot = build(args.archive)
    with args.out.open('x', encoding='utf-8') as stream:
        print(json.dumps(snapshot, indent=2, allow_nan=False), file=stream)
    print({key: len(rows) for key, rows in snapshot['runs'].items()})
