"""Paired, cold-start comparison with a genuine SCHED_OTHER reference."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import random
import sys
import time

from benchmark import ROOT, running, workload_group
from oeagent.experience import environment, read_history
from oeagent.linux import SCX, doctor
from oeagent.scx import join_partial, task_enabled

CONFIG = ROOT / 'configs/partial.json'
ARMS = ('native', 'throughput', 'latency', 'rules', 'memory', 'lean', 'adaptive')


# 原生对照保留原生调度类型；仅实验组主动加入 partial 调度，共用开始时刻以对齐测量窗口。
def worker(group, partial, cpu, ready, start, duration, period, delay, results):
    (group / 'cgroup.procs').write_text(str(os.getpid()))
    os.sched_setaffinity(0, {cpu})
    if partial:
        join_partial()
    policy = os.sched_getscheduler(0)
    ready.wait(timeout=5)
    begin = start.value
    end = begin + duration
    time.sleep(max(0., (begin - time.monotonic_ns()) / 1e9))
    row = dict(cpu=cpu, policy=policy, pid=os.getpid(), started=time.monotonic_ns())
    if period:
        wakes = []
        deadline = begin + delay + period
        while deadline <= end:
            remaining = deadline - time.monotonic_ns()
            if remaining > 0:
                time.sleep(remaining / 1e9)
            now = time.monotonic_ns()
            while deadline <= min(now, end):
                wakes.append(now - begin)
                deadline += period
        row['wakes'] = wakes
    else:
        data = b'X' * 65536
        count = 0
        while time.monotonic_ns() < end:
            hashlib.sha256(data).digest()
            count += 1
        row['blocks'] = count
    results.put(row)


def accounting(agent):
    if not agent:
        return None
    proc = Path('/proc') / str(agent.pid)
    status = (proc / 'status').read_text().splitlines()
    return dict(at=time.monotonic_ns(), cpu_ns=int((proc / 'schedstat').read_text().split()[0]),
                peak_kib=next(int(s.split()[1]) for s in status if s.startswith('VmHWM:')))


def measure(group, agent, workers, duration, period, delay):
    ctx = mp.get_context('fork')
    results = ctx.Queue()
    start = ctx.Value('q', 0)
    count = workers + bool(period)
    ready = ctx.Barrier(count + 1, action=None)
    jobs = [ctx.Process(target=worker, args=(group, agent is not None, i % 2, ready, start,
                                           duration, period if i == workers else 0, delay, results))
            for i in range(count)]
    trace = []
    try:
        for job in jobs:
            job.start()
        start.value = time.monotonic_ns() + 20_000_000
        ready.wait(timeout=5)
        before = accounting(agent)
        while time.monotonic_ns() < start.value + duration:
            try:
                enabled = sum(task_enabled(job.pid) for job in jobs)
                ops = (SCX / 'root/ops').read_text().strip() if enabled else ''
                trace.append([time.monotonic_ns() - start.value, enabled, ops])
            except (FileNotFoundError, ProcessLookupError):
                pass  # A detach can race this read. Check completed snapshots below.
            time.sleep(.04)
        after = accounting(agent)
        rows = [results.get(timeout=3) for job in jobs]
        for job in jobs:
            job.join(2)
            if job.exitcode != 0:
                raise RuntimeError('load worker failed')
    finally:
        for job in jobs:
            if job.pid and job.is_alive():
                job.terminate()
                job.join()
        results.close()
        results.join_thread()
    if any(row['policy'] != (7 if agent else 0) for row in rows):
        raise RuntimeError('worker policy mismatch')
    if not trace or (not agent and any(n for _, n, _ in trace)):
        raise RuntimeError('invalid worker readback')
    return dict(start=start.value, rows=rows, trace=trace, before=before, after=after)


def read_seq():
    if (SCX / 'state').read_text().strip() != 'disabled':
        raise RuntimeError('sched_ext busy')
    return int((SCX / 'enable_seq').read_text())


def trial(out, key, arm, case, prior):
    workers, seconds, period_ms, delay_ms = case
    with workload_group(True) as group:
        cmd = [sys.executable, '-B', '-m', 'oeagent', 'run', '--offline', '--backend', 'scx',
               '--config', str(CONFIG), '--samples', '0', '--interval', '.1', '--cpus', '0,1',
               '--cgroup', str(group)]
        if arm in ('throughput', 'latency'):
            cmd += ['--fixed', arm]
        if arm in ('memory', 'lean', 'adaptive'):
            cmd += ['--experience', str(prior)]
        if arm in ('lean', 'adaptive'):
            cmd += ['--sampling', arm]
        seq = read_seq()
        log = out / (key + '.jsonl')
        with (nullcontext() if arm == 'native' else running(cmd, log)) as agent:
            result = measure(group, agent, workers, seconds * 10**9, period_ms * 10**6, delay_ms * 10**6)
        final = read_seq()
        if arm != 'native':
            events = [json.loads(line) for line in log.read_text().splitlines()]
            active = {e['kernel_ops'] for e in events if e.get('kernel_ops')}
            seen = {ops for _, n, ops in result['trace'] if n == len(result['rows'])}
            if not active <= seen or (arm in ('throughput', 'latency') and not active):
                raise RuntimeError('incomplete worker readback: ' + key)
        elif seq != final:
            raise RuntimeError('external scheduler loaded during reference')
        result.update(arm=arm, case=case, seq=[seq, final], cmd=cmd if agent else [])
        (out / (key + '.json')).write_text(json.dumps(result))
        print(key, seq, final, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--prior', type=Path, required=True)
    parser.add_argument('--seed', type=int, required=True)
    parser.add_argument('--repeat', type=int, required=True)
    parser.add_argument('--arms', nargs='+', choices=ARMS, required=True)
    parser.add_argument('--case', type=int, nargs=4, action='append', required=True,
                        metavar=('WORKERS', 'SECONDS', 'PERIOD_MS', 'DELAY_MS'))
    args = parser.parse_args()
    if not 1 <= args.repeat <= 30 or len(set(args.arms)) != len(args.arms) or 'native' not in args.arms:
        parser.error('require 1..30 repeats and distinct arms including native')
    for workers, seconds, period, delay in args.case:
        if not (2 <= workers <= 32 and 2 <= seconds <= 120 and 0 <= period <= 100
                and 0 <= delay <= (seconds - 1) * 1000 and (period or not delay)):
            parser.error('invalid workload')
    env = environment(CONFIG, [0, 1])
    if not read_history(args.prior, env):
        parser.error('prior unavailable for this machine')
    out = args.out.resolve()
    out.mkdir()
    prior = out / 'prior.json'
    prior.write_bytes(args.prior.read_bytes())
    rng = random.Random(args.seed)
    order = []
    for i in range(args.repeat):
        for j in rng.sample(range(len(args.case)), len(args.case)):
            for arm in rng.sample(args.arms, len(args.arms)):
                order.append((f'{i}-{j}-{arm}', arm, args.case[j]))
    meta = dict(host=doctor(), env=env, order=order, argv=sys.argv, seq=read_seq())
    (out / 'plan.json').write_text(json.dumps(meta, indent=2))
    for key, arm, case in order:
        trial(out, key, arm, case, prior)
    if environment(CONFIG, [0, 1]) != env or prior.read_bytes() != args.prior.read_bytes():
        raise RuntimeError('experiment inputs changed')
    (out / 'complete.json').write_text(json.dumps(dict(count=len(order), seq=read_seq())))


if __name__ == '__main__':
    main()
