"""Bounded two-CPU live demo. Run on a dedicated Linux test host as root."""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import signal
import sys
import time

from benchmark import ROOT, workload_group
from oeagent.core import Engine, Gate, LoadSkill, Registry
from oeagent.live_status import LiveStatus
from oeagent.linux import CGROOT, ProcSensor, SCX, totals
from oeagent.scx import Scx, join_partial, load_config, task_enabled

# Seconds, phase, fraction of each CPU's configured peak.
PLAN = [(30, '空闲', 0), (40, '轻载', .43), (60, '中载', .75),
        (60, '计算', 1), (60, '混合', .9), (40, '降载', .43), (30, '恢复', 0)]


def worker(group, cpu, role, peak, phase, ready, limit):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)
    os.sched_setaffinity(0, {cpu})
    (group / 'cgroup.procs').write_text(str(os.getpid()))
    join_partial()
    data = bytes(65536)
    ready.value = 1
    # Align contenders to the same 100 ms window. Never carry missed work forward.
    period = .1
    end = time.monotonic() + limit
    tick = time.monotonic()
    while tick < end and os.getppid() == mp.parent_process().pid:
        index = phase.value
        _, name, scale = PLAN[index]
        mixed = name == '混合'
        deadline = (int(tick / period) + 1) * period
        if role == 'timer' and mixed:
            time.sleep(.005)
        else:
            share = .5 if mixed and role != 'timer' else float(role == 'main')
            budget = period * peak * scale * share
            stop = time.process_time() + budget
            while time.process_time() < stop and time.monotonic() < deadline:
                hashlib.sha256(data).digest()
            time.sleep(max(0, deadline - time.monotonic()))
        tick = time.monotonic()


def reap(job):
    if job.is_alive():
        job.terminate()
    job.join(2)
    if job.is_alive():
        job.kill()
        job.join()


def counters(cpus):
    stat = Path('/proc/stat').read_text()
    return [totals(stat, {cpu}) for cpu in cpus]


# 双核现场演示驱动；运行依赖专用 Linux 主机，不能用回放数据代替现场观测。
def run(args, cpus, peaks):
    cfg = load_config(ROOT / 'configs/partial.json')
    if any(p.get('scope') != 'partial' for p in cfg['profiles'].values()):
        raise RuntimeError('仅允许局部调度')
    ctx = mp.get_context('fork')
    phase = ctx.RawValue('i', 0)
    jobs, flags = [], []
    duration = sum(args.seconds or seconds for seconds, _, _ in PLAN)
    with ExitStack() as stack:
        group = stack.enter_context(workload_group(True))
        log = stack.enter_context(args.out.open('x', encoding='utf-8'))
        for cpu, peak in zip(cpus, peaks):
            for role in ('main', 'peer', 'timer'):
                flag = ctx.RawValue('i', 0)
                job = ctx.Process(target=worker, args=(group, cpu, role, peak, phase,
                                                       flag, duration + 30))
                job.start()
                stack.callback(reap, job)
                jobs.append(job)
                flags.append(flag)
        timeout = time.monotonic() + 5
        while not all(f.value for f in flags):
            if time.monotonic() >= timeout or not all(j.is_alive() for j in jobs):
                raise RuntimeError('工作进程启动失败')
            time.sleep(.02)
        status = stack.enter_context(LiveStatus('apply'))
        actuator = Scx(cfg['profiles'])
        stack.callback(actuator.close)
        registry = Registry()
        stack.callback(registry.close)
        sensor = ProcSensor(registry, cpus, group)
        engine = Engine(LoadSkill(cfg['thresholds']),
                        Gate(cfg['stable_samples'], cfg['cooldown_s']), actuator)
        start = time.monotonic()
        previous = counters(cpus)
        print(f'日志 {args.out}，预计 {duration} 秒，Ctrl+C 停止', flush=True)
        changes = ['default']
        for i, (seconds, name, scale) in enumerate(PLAN):
            phase.value = i
            end = time.monotonic() + (args.seconds or seconds)
            target = [round(100 * p * scale, 1) for p in peaks]
            readings = []
            print(f'\n{name}  CPU {cpus}  工作负载目标 {target} %', flush=True)
            while time.monotonic() < end:
                sample = sensor.sample(.5)
                elapsed = time.monotonic() - start
                current = counters(cpus)
                usage = [round(100 * (1 - (d-b)/max(1, c-a)), 1)
                         for (a,b),(c,d) in zip(previous, current)]
                previous = current
                readings.append(usage)
                if not all(j.is_alive() for j in jobs):
                    raise RuntimeError('工作进程提前退出')
                row = engine.step(sample, elapsed)
                if row['action'] == 'switch':
                    changes.append(row['active'])
                if any(task_enabled(j.pid) != (row['active'] != 'default') for j in jobs):
                    raise RuntimeError('工作进程与调度器状态不一致')
                record = dict(event='sample', t=round(elapsed, 3), phase=name, cpus=cpus,
                              target_pct=target, host_pct=usage, sample=asdict(sample),
                              kernel_ops=actuator.ops(), **row)
                print(json.dumps(record, ensure_ascii=False), file=log, flush=True)
                status.publish(dict(record, backend='scx', source='live', decision_source='rules'))
                print(f"{elapsed:6.1f}s {name}  实测 {usage}%  {row['active']} "
                      f"{row['action']}  {row['reason']}", flush=True)
            means = [round(sum(values) / len(values), 1) for values in zip(*readings)]
            print(f'{name} 阶段各核平均占用 {means}%', flush=True)
        print('实测切换路径', ' → '.join(changes), flush=True)


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--peak', nargs=2, type=int, default=[80, 75], help='两个核心的峰值百分比 (1..85)')
    parser.add_argument('--seconds', type=int, help='统一每阶段时长 (3..120 秒)')
    parser.add_argument('--out', type=Path, default=Path(time.strftime('showcase-%Y%m%d-%H%M%S.jsonl')))
    args = parser.parse_args()
    cpus = sorted(os.sched_getaffinity(0))[:2]
    if len(cpus) != 2 or not all(1 <= n <= 85 for n in args.peak):
        parser.error('需要两个可用核心，峰值范围 1..85')
    if args.seconds is not None and not 3 <= args.seconds <= 120:
        parser.error('每阶段时长范围 3..120 秒')
    state = SCX / 'state'
    for group in CGROOT.glob('oeagent-bench-*'):
        try:
            if (group / 'cgroup.procs').read_text().strip():
                parser.error('已有 benchmark 或演示负载运行，请等其结束')
        except FileNotFoundError:
            pass
    if state.read_text().strip() != 'disabled':
        parser.error('已有调度器运行，请等其退出')
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        run(args, cpus, [n / 100 for n in args.peak])
    except KeyboardInterrupt:
        sys.exit(130)
    finally:
        status = state.read_text().strip()
        print('退出时 sched_ext:', status)
        if status != 'disabled':
            raise RuntimeError('调度器未恢复，请检查内核状态')
