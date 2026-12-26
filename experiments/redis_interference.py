"""Redis GETs, a metered batch job and a fixed amount of periodic CPU work."""
import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import resource
from pathlib import Path
import subprocess
import time

from benchmark import ROOT, workload_group
from oeagent.core import Engine, Gate, Sample
from oeagent.linux import doctor
from oeagent.redis_choice import ChoiceSkill, context, select
from oeagent.scx import ResidentScx, load_config, task_enabled
from oeagent.service import DYNAMIC_ARMS, ROLLBACK_ARMS, InterferenceSkill, RollbackGate
from redis_load import join_workload, run_redis
from redis_proxy import connection
from redis_schedule import plan


def periodic_job(args, group, partial, base, record):
    join_workload(args.cpu, group, partial)
    data = b'X' * 65536
    deadline = time.monotonic() + args.warmup + 12
    while not base.value:
        if time.monotonic() > deadline:
            raise TimeoutError('measurement clock missing')
        time.sleep(.02)
    for slot, episode in enumerate(args.episodes):
        start = base.value + episode['offset_us'] * 1000
        period = episode['period_us'] * 1000
        for index in range(episode['bursts']):
            remaining = start + index * period - time.monotonic_ns()
            if remaining > 0:
                time.sleep(remaining / 1e9)
            if index == 0:
                record[3 * slot] = time.monotonic_ns()
            for _ in range(episode['blocks']):
                hashlib.sha256(data).digest()
            record[3 * slot + 1] += 1
        record[3 * slot + 2] = time.monotonic_ns()
    # Stay in the group until final thread verification.
    time.sleep(args.seconds + 10)


def initial_profile(args):
    if args.arm == 'choice':
        return args.selection['initial']
    return {'default': 'default', 'target': 'latency', 'all': 'latency'}.get(args.arm, 'throughput')


class Interference:
    def __init__(self, args, pipe):
        self.args = args
        self.windows_per_s = args.sample_hz
        self.pipe = pipe
        self.base = mp.RawValue('Q', 0)
        self.record = mp.RawArray('Q', 3 * len(args.episodes))
        self.stamps = None
        if args.proxy_us is not None:
            self.stamps = mp.RawArray('Q', 2 * args.seconds * args.rate)

    def connection(self, client):
        return connection(client, self.args, self.base, self.stamps)

    def barrier(self, message):
        self.pipe.send(message)
        ack = self.pipe.recv() if self.pipe.poll(10) else None
        if message['event'] == 'finish' and isinstance(ack, bool):
            self.final_partial = ack
        elif ack != 'ok':
            raise RuntimeError('controller did not acknowledge workload')

    def prepare(self, tid, jobs, group, partial):
        job = mp.get_context('fork').Process(target=periodic_job,
            args=(self.args, group, partial, self.base, self.record))
        job.start()
        jobs.append(job)
        self.barrier(dict(event='bind', tid=tid, jobs=[j.pid for j in jobs]))

    def ready(self, ops):
        self.barrier(dict(event='ready', ops=ops))

    def start(self, base):
        self.base.value = base

    def finish(self, checkpoints):
        records = []
        for index, episode in enumerate(self.args.episodes):
            start, completed, end = self.record[3 * index:3 * index + 3]
            if completed != episode['bursts'] or end <= start:
                raise RuntimeError('periodic work incomplete')
            records.append(dict(start_ns=start, end_ns=end, bursts=completed))
        self.barrier(dict(event='finish', base_ns=self.base.value, episodes=records,
                          checkpoints=checkpoints))


def client_process(args, group, pipe):
    with pipe:
        scenario = Interference(args, pipe)
        stats = run_redis(args, [args.cpu], group, initial_profile(args) != 'default',
                          args.out / 'windows.jsonl', pipe.send, scenario)
        pipe.send(dict(event='summary', stats=stats))


def bind(args, scheduler, group, message):
    tid = message['tid']
    if str(tid) not in (group / 'cgroup.procs').read_text().split():
        raise RuntimeError('service outside trial group')
    if initial_profile(args) == 'default':
        scheduler.assert_default()
        return
    scope = 'all' if args.arm == 'all' else 'target'
    for label, profile in scheduler.profiles.items():
        mode = 'latency' if label == 'latency' else 'short_head'
        profile['argv'][1:] = ['service', mode, str(tid), scope]
        profile['ops'] = 'oe_service'
    scheduler.apply(initial_profile(args))


def verify(scheduler, group, identity, partial, checked_active=None):
    members = {int(t) for t in (group / 'cgroup.threads').read_text().split()}
    if not {identity['tid'], *identity['jobs']}.issubset(members):
        raise RuntimeError('trial thread missing')
    if any(task_enabled(t) != partial for t in members):
        raise RuntimeError('unexpected scheduling class')
    # Engine.step already reads the kernel and mode map after its decision.
    active = scheduler.current if checked_active is None else checked_active
    ops = scheduler.ops()
    if ops != ('oe_service' if partial else ''):
        raise RuntimeError('unexpected ops')
    return dict(threads=len(members), active=active, ops=ops,
                mode=scheduler.wake_mode, sequence=scheduler.enable_seq(),
                loader=scheduler.proc.pid if partial else None)


def usage(loader):
    # Sample both ends of the control loop. Redis and the load driver run
    # in separate processes and are excluded from these CPU clocks.
    runtime = 0
    peak = 0
    if loader is not None:
        proc = Path('/proc') / str(loader)
        runtime = int((proc / 'schedstat').read_text().split()[0])
        peak = next(int(line.split()[1]) for line in (proc / 'status').read_text().splitlines()
                    if line.startswith('VmHWM:'))
    return dict(wall_ns=time.monotonic_ns(), controller_ns=time.process_time_ns(),
                loader_ns=runtime, controller_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                loader_peak_kib=peak)


# 把实验策略切换接到实际执行器，供各干扰场景在同一控制接口下比较。
class TrialScheduler(ResidentScx):
    def apply(self, label):
        if label == 'default' and self.proc is not None:
            self.before_detach = usage(self.proc.pid)
        super().apply(label)


def control(args, group, scheduler, pipe, log):
    partial = initial_profile(args) != 'default'
    count = 0
    total = args.sample_hz * args.seconds
    skill = InterferenceSkill.for_arm(args.arm, args.target_ms, args.batch_floor)
    gate = RollbackGate(skill) if args.arm in ROLLBACK_ARMS else Gate(2, .25)
    if args.arm == 'choice':
        skill = ChoiceSkill(args.selection, args.target_ms, args.batch_floor, args.sample_hz)
        gate = Gate(1, 0)  # ChoiceSkill already requires sustained evidence for rollback.
    engine = Engine(skill, gate, scheduler)
    result = {}
    while pipe.poll(15):
        message = pipe.recv()
        event = message.get('event', 'sample')
        if event == 'bind':
            identity = message
            bind(args, scheduler, group, message)
            result['identity'] = message
            pipe.send('ok')
        elif event == 'ready':
            status = verify(scheduler, group, identity, partial)
            result['initial'] = status
            previous = scheduler.service_counters() if partial else {}
            result['usage_start'] = usage(result['initial']['loader'])
            pipe.send('ok')
        elif event == 'summary':
            if count != total or 'finish' not in result:
                raise RuntimeError('missing windows')
            return dict(**result, **message['stats'])
        else:
            if event == 'finish':
                result['finish'] = message
                message = dict(interval=count)
            if message['interval'] != count:
                raise RuntimeError('out of order window')
            counters = scheduler.service_counters() if partial else {}
            delta = {key: value - previous[key] for key, value in counters.items()}
            previous = counters
            if any(v < 0 for v in delta.values()):
                raise RuntimeError('scheduler counters reset')
            if args.arm != 'all' and delta.get('other_preempts', 0):
                raise RuntimeError('non-service preemption in targeted policy')
            active = status['active']
            if args.arm in (*DYNAMIC_ARMS, 'choice') and event == 'sample':
                message.update(active=active, other_wakes_per_s=delta.get('other_wakes', 0) * args.sample_hz)
                decision_ns = time.monotonic_ns()
                decision = engine.step(Sample(0, 0, 0, {'service': message}), decision_ns / 1e9)
                decision['decision_ns'] = decision_ns
                if decision['before'] != active:
                    raise RuntimeError('profile changed between samples')
                if partial and decision['active'] == 'default':
                    partial = False
                    result['loader_before_detach'] = scheduler.before_detach
                status = verify(scheduler, group, identity, partial, decision['active'])
                skill.confirmed(decision)
            else:
                status = verify(scheduler, group, identity, partial)
                if status['active'] != active:
                    raise RuntimeError('unexpected profile change')
                decision = dict(before=active, active=active, action='hold', reason='fixed policy')
            if status['sequence'] != result['initial']['sequence']:
                raise RuntimeError('scheduler was reloaded')
            row = dict(sample=message, counters=delta, decision=decision, status=status,
                       verified_ns=time.monotonic_ns())
            print(json.dumps(row), file=log, flush=True)
            count += 1
            if event == 'finish':
                result['usage_end'] = usage(status['loader'])
                if 'loader_before_detach' in result:
                    for key in ('loader_ns', 'loader_peak_kib'):
                        result['usage_end'][key] = result['loader_before_detach'][key]
                pipe.send(partial)
    raise TimeoutError('missing workload telemetry')


def trial(args, group, scheduler):
    context = mp.get_context('spawn')
    parent, child = context.Pipe()
    client = context.Process(target=client_process, args=(args, group, child))
    client.start()
    child.close()
    try:
        os.sched_setaffinity(0, {args.control_cpu})
        with parent, (args.out / 'actions.jsonl').open('x') as log:
            result = control(args, group, scheduler, parent, log)
    finally:
        parent.close()
        client.join(timeout=12)
        if client.is_alive():
            client.terminate()
            client.join()
    if client.exitcode:
        raise RuntimeError('client failed')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--arm', required=True, choices=['default', 'head', 'all', 'target', 'choice', *DYNAMIC_ARMS])
    parser.add_argument('--calibration', type=Path, help='local paired evidence for --arm choice')
    parser.add_argument('--seed', type=int, help='three randomized CPU bursts, one per phase')
    parser.add_argument('--proxy-us', type=int, help='relay replies throughout, delay only in phase two')
    parser.add_argument('--proxy-cpu', type=int, default=1)
    parser.add_argument('--target-ms', type=float, default=2.5)
    parser.add_argument('--batch-floor', type=float, default=9000)
    parser.add_argument('--sample-hz', type=int, choices=[20, 50], default=20)
    parser.add_argument('--rate', type=int, default=3500)
    parser.add_argument('--phase-seconds', type=int, default=6)
    parser.add_argument('--period-us', type=int, default=4000)
    parser.add_argument('--blocks', type=int, default=20)
    parser.add_argument('--redis-server', default='redis-server')
    parser.add_argument('--cpu', type=int, default=0)
    parser.add_argument('--client-cpu', type=int, default=2)
    parser.add_argument('--control-cpu', type=int, default=3)
    args = parser.parse_args()
    calibration = vars(args).pop('calibration')
    if calibration and args.arm != 'choice':
        parser.error('--calibration requires --arm choice')
    cpus = {args.cpu, args.client_cpu, args.control_cpu}
    if len(cpus) != 3 or not cpus.issubset(os.sched_getaffinity(0)):
        parser.error('need three distinct available CPUs')
    if args.proxy_us is not None:
        if (args.proxy_cpu in cpus or args.proxy_cpu not in os.sched_getaffinity(0)
                or not 0 <= args.proxy_us <= 20000):
            parser.error('need a separate proxy CPU and delay of 0..20000 us')
    if (not 4 <= args.phase_seconds <= 30 or not 100 <= args.rate <= 20000 or args.rate % args.sample_hz
            or not math.isfinite(args.batch_floor) or args.batch_floor <= 0
            or not 250 <= args.period_us <= 10000 or not 1 <= args.blocks <= 100
            or not math.isfinite(args.target_ms) or args.target_ms <= 0):
        parser.error('invalid duration, rate, work or target')
    args.seconds = args.phase_seconds * 3
    args.warmup = 2
    args.workers = 2
    args.episodes = plan(args.phase_seconds, args.period_us, args.blocks, args.seed, args.proxy_us)
    cfg = load_config(ROOT / 'configs/partial.json')
    files = ['experiments/redis_proxy.py', 'experiments/redis_schedule.py',
             'experiments/redis_interference.py', 'experiments/redis_load.py', 'oeagent/scx.py',
             'oeagent/core.py', 'oeagent/service.py', 'oeagent/redis_choice.py', 'extensions/oe_scx.bpf.c', 'extensions/oe_scx.c',
             'extensions/oe_service.bpf.c', 'extensions/oe-scx', 'extensions/oe_service.bpf.o',
             'extensions/Makefile', 'configs/partial.json']
    info = dict(args=vars(args), environment=doctor(),
                redis=subprocess.check_output([args.redis_server, '--version'], text=True).strip(),
                sha256={f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in files})
    if args.arm == 'choice':
        history = json.loads(calibration.read_bytes()) if calibration else None
        info['calibration'] = history
        info['selection'] = select(history, context(info), args.target_ms, args.batch_floor)
        print('choice', info['selection'], flush=True)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'environment.json').write_text(json.dumps(info, indent=2, default=str))
    if args.arm == 'choice':
        args.selection = info['selection']
    with workload_group(True) as group:
        scheduler = TrialScheduler(cfg['profiles'], scheduler_cpus={args.control_cpu})
        try:
            result = trial(args, group, scheduler)
        finally:
            scheduler.close()
            scheduler.assert_default()
    result['restored'] = True
    (args.out / 'complete.json').write_text(json.dumps(result, indent=2))
    print(args.arm, result['p99_ms'], result['blocks_per_s'], flush=True)


if __name__ == '__main__':
    main()
