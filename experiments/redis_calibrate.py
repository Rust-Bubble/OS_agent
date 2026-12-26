"""Build local Redis calibration from independently verified native/target/head pairs."""
import argparse
import json
import math
from pathlib import Path

from check_interference import check_run
from oeagent.redis_choice import ARMS, context


# 以独立验证过的原生、定向抢占和队首插入结果构造校准数据；这些测量必须具备可比的运行上下文。
def build(directories):
    pairs = []
    reference = None
    for path in directories:
        row = {}
        settings = None
        for arm in ARMS:
            folder = path / arm
            info = json.loads((folder / 'environment.json').read_bytes())
            args = info['args']
            signature = {k: v for k, v in args.items() if k not in ('arm', 'out')}
            if args['arm'] != arm or (settings is not None and settings != signature):
                raise ValueError(f'unpaired settings: {path}')
            settings = signature
            source = (context(info), info['sha256'])
            if reference is not None and reference != source:
                raise ValueError('mixed calibration environments or builds')
            reference = source
            metrics = check_run(folder)
            events = map(json.loads, (folder / 'actions.jsonl').read_bytes().splitlines())
            windows = sorted(e['sample']['p99_ms'] for e in events if 'p99_ms' in e['sample'])
            row[arm] = dict(p99_ms=metrics['p99_ms'], blocks_per_s=metrics['blocks_per_s'],
                            window_p90_ms=windows[math.ceil(.9 * len(windows)) - 1])
        pairs.append(dict(seed=settings['seed'], **row))
    if len(pairs) < 3 or len({p['seed'] for p in pairs if type(p['seed']) is int}) != len(pairs):
        raise ValueError('need at least three distinct paired seeds')
    return dict(version=1, context=reference[0], sources=reference[1], pairs=pairs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('pairs', nargs='+', type=Path)
    args = parser.parse_args()
    history = build(args.pairs)
    with args.out.open('x') as stream:
        json.dump(history, stream, indent=2, allow_nan=False)
