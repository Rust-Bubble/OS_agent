"""Live P99 feedback trial on one Redis process with a fixed-rate client."""
import argparse
import csv
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
from statistics import median
import subprocess
import time

from benchmark import ROOT, workload_group
from oeagent.core import Engine, Gate, Sample
from oeagent.linux import doctor
from oeagent.scx import ResidentScx, Scx, load_config, task_enabled
from oeagent.service import PolicyMeasurement, ServiceSkill
from redis_load import run_redis


ARMS = {'throughput': 'short_head', 'latency': 'latency'}


# 为后续在线反馈提供实测策略参照；校准与运行时决策属于不同阶段。
def calibrate(directory):
    info = json.loads((directory / 'environment.json').read_bytes())
    done = json.loads((directory / 'complete.json').read_bytes())
    with (directory / 'raw.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    if info['args']['load'] != 'redis' or not done['restored'] or done['runs'] != len(rows):
        raise ValueError('a completed Redis calibration is required')
    measurements = []
    for profile, arm in ARMS.items():
        filename = f'extensions/oe_{arm}.bpf.o'
        if hashlib.sha256((ROOT / filename).read_bytes()).hexdigest() != info['sha256'][filename]:
            raise ValueError(f'calibration object mismatch: {filename}')
        group = [r for r in rows if r['arm'] == arm]
        if len(group) < 3 or any(r['worker_ops'] != 'oe_' + arm for r in group):
            raise ValueError(f'insufficient verified runs of {arm}')
        measurements.append(PolicyMeasurement(profile, max(float(r['p99_ms']) for r in group),
                                              median(float(r['blocks_per_s']) for r in group)))
    return measurements


def client_process(args, group, sender):
    with sender:
        result = run_redis(args, [args.cpu], group, True, args.out / 'windows.jsonl', sender.send)
        sender.send({'summary': result})


def control(args, group, scheduler, skill, cfg):
    engine = Engine(skill, Gate(cfg['stable_samples'], cfg['cooldown_s']), scheduler)
    context = mp.get_context('spawn')
    receiver, sender = context.Pipe(duplex=False)
    client = context.Process(target=client_process, args=(args, group, sender))
    client.start()
    os.sched_setaffinity(0, {args.control_cpu})
    sender.close()
    windows = 0
    try:
        with receiver, (args.out / 'actions.jsonl').open('x') as log:
            while receiver.poll(12):
                data = receiver.recv()
                if 'summary' in data:
                    if windows != args.seconds - 1:
                        raise RuntimeError('missing service measurement windows')
                    return data['summary']
                if data['second'] != windows:
                    raise RuntimeError('out of sequence service measurement')
                target = args.targets[windows // args.phase_seconds]
                windows += 1
                active = scheduler.current
                data.update(active=active, target_ms=target)
                # The skill uses only application counters in extras.
                sample = Sample(0, 0, 0, {'service': data})
                before = time.monotonic_ns()
                # An operator's new objective takes effect at the boundary.
                # Never evaluate the previous window against the new objective.
                next_target = args.targets[windows // args.phase_seconds]
                if next_target != target and not args.defer_target:
                    desired, reason = skill.set_target(next_target)
                    scheduler.apply(desired)
                    engine.gate.committed(time.monotonic())
                    decision = dict(before=active, desired=desired, active=scheduler.current,
                                    action='switch' if active != desired else 'hold',
                                    reason=reason, source='target', target_ms=next_target)
                else:
                    decision = engine.step(sample, before / 1e9)
                    decision['source'] = 'feedback'
                    skill.confirmed(decision, data)
                tids = (group / 'cgroup.threads').read_text().split()
                if len(tids) < args.workers + 1 or not all(task_enabled(tid) for tid in tids):
                    raise RuntimeError('service or batch task did not enter SCHED_EXT')
                ops = scheduler.ops()
                if ops != cfg['profiles'][decision['active']]['ops']:
                    raise RuntimeError('unexpected ops after decision')
                if scheduler.current != decision['active']:
                    raise RuntimeError('unexpected policy after decision')
                sequence = scheduler.enable_seq()
                end = time.monotonic_ns()
                event = dict(measurement=data, decision=decision, ops=ops, threads=len(tids),
                             enable_seq=sequence, decision_ns=before, loader_pid=scheduler.proc.pid,
                             wake_mode=scheduler.wake_mode if args.resident else None,
                             verified_ns=end, control_ms=(end - before) / 1e6)
                print(json.dumps(event), file=log, flush=True)
                if decision['action'] == 'switch':
                    print('window', data['second'], 'target', decision.get('target_ms', target),
                          'ms ->', ops, decision['active'], round(event['control_ms'], 3), 'ms', flush=True)
        raise TimeoutError('service telemetry timed out')
    finally:
        # A closed receiver makes the client leave through run_redis cleanup.
        client.join(timeout=10)
        if client.is_alive():
            client.terminate()
            client.join()
        if client.exitcode:
            raise RuntimeError(f'client exited with status {client.exitcode}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--calibration', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--resident', action='store_true',
                        help='keep one partial scheduler attached and update its wake mode')
    parser.add_argument('--defer-target', action='store_true',
                        help='baseline: apply normal telemetry voting to target changes')
    parser.add_argument('--targets', nargs='+', type=float, default=[2.5, 1.0, 2.5])
    parser.add_argument('--phase-seconds', type=int, default=8)
    parser.add_argument('--rate', type=int, default=2000)
    parser.add_argument('--redis-server', default='redis-server')
    parser.add_argument('--cpu', type=int, default=0)
    parser.add_argument('--client-cpu', type=int, default=2)
    parser.add_argument('--control-cpu', type=int, default=3)
    args = parser.parse_args()
    args.workers = 2
    args.warmup = 2
    args.seconds = args.phase_seconds * len(args.targets)
    cpus = {args.cpu, args.client_cpu, args.control_cpu}
    if len(cpus) != 3 or not cpus.issubset(os.sched_getaffinity(0)):
        parser.error('need three distinct available CPUs')
    if (not 100 <= args.rate <= 20000 or args.phase_seconds < 4 or args.seconds > 120
            or not all(math.isfinite(t) and t > 0 for t in args.targets)):
        parser.error('invalid rate, duration or latency target')
    cfg = load_config(ROOT / 'configs/partial.json')
    for slot, arm in ARMS.items():
        profile = cfg['profiles'][slot]
        profile['argv'][1:] = ['resident', arm] if args.resident else [arm]
        profile['ops'] = 'oe_resident' if args.resident else 'oe_' + arm
    measures = calibrate(args.calibration)
    skill = ServiceSkill(measures)
    initial, reason = skill.set_target(args.targets[0])
    metadata = dict(args=vars(args), environment=doctor(), config=cfg, initial=initial,
                    reason=reason, measurements=[vars(m) for m in measures],
                    redis=subprocess.check_output([args.redis_server, '--version'], text=True).strip())
    files = ['experiments/redis_feedback.py', 'experiments/redis_load.py', 'oeagent/service.py',
             'oeagent/core.py', 'oeagent/scx.py', 'extensions/oe-scx', 'extensions/oe_latency.bpf.o',
             'extensions/oe_short_head.bpf.o']
    files.extend(['extensions/oe_scx.c', 'extensions/oe_scx.bpf.c', 'extensions/Makefile'])
    if args.resident:
        files.extend(['extensions/oe_resident.bpf.o', 'extensions/oe_resident.bpf.c'])
    metadata['sha256'] = {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in files}
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'environment.json').write_text(json.dumps(metadata, default=str, indent=2))
    with workload_group(True) as group:
        adapter = ResidentScx if args.resident else Scx
        scheduler = adapter(cfg['profiles'], scheduler_cpus={args.control_cpu})
        try:
            scheduler.apply(initial)
            initial_seq = scheduler.enable_seq()
            initial_pid = scheduler.proc.pid
            # The spawned client inherits the original mask, then pins its own threads.
            summary = control(args, group, scheduler, skill, cfg)
            final_profile = scheduler.current
            final_seq = scheduler.enable_seq()
            if args.resident and (initial_seq != final_seq or initial_pid != scheduler.proc.pid):
                raise RuntimeError('resident scheduler changed during trial')
            summary.update(initial_seq=initial_seq, final_seq=final_seq, initial_pid=initial_pid,
                           final_pid=scheduler.proc.pid, final_profile=final_profile)
        finally:
            scheduler.close()
            scheduler.assert_default()
    (args.out / 'complete.json').write_text(json.dumps(dict(restored=True, **summary), indent=2))


if __name__ == '__main__':
    main()
