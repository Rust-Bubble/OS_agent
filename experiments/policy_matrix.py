"""Fixed-policy ablation. Run as root on an idle sched_ext development host."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import time

from benchmark import ROOT, workload_group
from oeagent.linux import doctor, parse_cpus
from oeagent.scx import Scx
from workload import run_load

# The normal Agent has two policy slots. Use the matching slice slot with
# a specific loader argument for each experimental build.
POLICIES = {
    'default': ('default', 0, 'kernel'),
    'short_head': ('latency', 1, 'head'),
    'latency': ('latency', 1, 'preempt'),
    'throughput': ('throughput', 6, 'head'),
    'long_preempt': ('throughput', 6, 'preempt'),
}


# 固定策略之间的对比用于分离策略设置的影响，不应解读为自适应控制器的在线收益。
def trial(args, arm, cpus, group, log):
    slot, slice_ms, wake = POLICIES[arm]
    partial = arm != 'default'
    expected = 'oe_' + arm if partial else ''
    profile = {'scope': 'partial', 'ops': expected,
               'argv': [str(ROOT / 'extensions/oe-scx'), arm]}
    scheduler = Scx({slot: profile})
    try:
        start = time.monotonic()
        scheduler.apply(slot)
        ready_ms = (time.monotonic() - start) * 1000
        if args.load == 'timer':
            result = run_load(cpus, args.seconds, args.workers, 'mixed', group, partial)
        else:
            from redis_load import run_redis
            result = run_redis(args, cpus, group, partial, log)
        if (scheduler.current != slot or scheduler.ops() != expected
                or result['worker_ops'] != expected):
            raise RuntimeError(f'{arm}: inconsistent kernel or worker state')
        return dict(arm=arm, slice_ms=slice_ms, wake=wake, ready_ms=ready_ms,
                    enable_seq=scheduler.enable_seq(), **result)
    finally:
        scheduler.close()
        scheduler.assert_default()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--load', choices=('timer', 'redis'), required=True)
    parser.add_argument('--cpus', default='0,1')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--seconds', type=int, default=6)
    parser.add_argument('--repeat', type=int, default=5)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--arms', nargs='+', choices=POLICIES, default=list(POLICIES))
    parser.add_argument('--redis-server', default='redis-server')
    parser.add_argument('--client-cpu', type=int, default=2)
    parser.add_argument('--rate', type=int, default=2000)
    parser.add_argument('--warmup', type=int, default=2)
    args = parser.parse_args()
    cpus = sorted(parse_cpus(args.cpus))
    allowed = os.sched_getaffinity(0)
    if not cpus or not allowed.issuperset(cpus) or len(set(args.arms)) != len(args.arms):
        parser.error('check available CPUs and duplicate arms')
    if not (1 <= args.repeat <= 50 and 1 <= args.seconds <= 120 and 0 <= args.workers <= 32):
        parser.error('repeat 1..50, seconds 1..120, workers 0..32')
    if args.load == 'timer' and not args.workers:
        parser.error('timer requires at least one compute worker')
    metadata = {'args': vars(args), 'environment': doctor(), 'policies': POLICIES}
    if args.load == 'redis':
        if len(cpus) != 1 or args.client_cpu not in allowed.difference(cpus):
            parser.error('Redis requires one workload CPU and a separate client CPU')
        if not (1 <= args.warmup <= 60 and 100 <= args.rate <= 20000):
            parser.error('warmup 1..60, rate 100..20000')
        metadata['redis'] = subprocess.check_output([args.redis_server, '--version'], text=True).strip()
    files = ['extensions/oe-scx', 'extensions/oe_scx.c', 'extensions/oe_scx.bpf.c',
             'extensions/Makefile', 'experiments/policy_matrix.py', 'oeagent/scx.py',
             'experiments/workload.py', 'experiments/benchmark.py']
    if args.load == 'redis':
        files.append('experiments/redis_load.py')
    files.extend(f'extensions/oe_{arm}.bpf.o' for arm in args.arms if arm != 'default')
    metadata['sha256'] = {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in files}
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'environment.json').write_text(json.dumps(metadata, default=str, indent=2))
    order = args.arms.copy()
    random.Random(args.seed).shuffle(order)
    writer = None
    with (args.out / 'raw.csv').open('x', newline='') as stream:
        for repeat in range(args.repeat):
            # Each arm occupies every position once per full rotation.
            for arm in order:
                log = args.out / f'{repeat}-{arm}.jsonl'
                with workload_group(True) as group:
                    row = dict(repeat=repeat, **trial(args, arm, cpus, group, log))
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()
                print(repeat, arm, 'p99_ms', round(row['p99_ms'], 3),
                      'blocks/s', round(row['blocks_per_s']), flush=True)
            order = order[1:] + order[:1]
    (args.out / 'complete.json').write_text(json.dumps({'restored': True, 'runs': args.repeat * len(order)}))


if __name__ == '__main__':
    main()
