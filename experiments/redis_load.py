"""Fixed-rate Redis GET load over a private Unix socket with same-CPU batch jobs."""
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time

from oeagent.linux import SCX
from oeagent.scx import join_partial, task_enabled

GET = b'*2\r\n$3\r\nGET\r\n$4\r\nitem\r\n'
VALUE = b'X' * 128
REPLY = b'$128\r\n' + VALUE + b'\r\n'


def join_workload(cpu, group, partial):
    os.sched_setaffinity(0, {cpu})
    (group / 'cgroup.procs').write_text(str(os.getpid()))
    if partial:
        join_partial()


def compute(cpu, group, partial, count, lifetime):
    join_workload(cpu, group, partial)
    data = b'X' * 65536
    end = time.monotonic() + lifetime
    while time.monotonic() < end:
        hashlib.sha256(data).digest()
        count.value += 1


def check_workers(server, jobs, partial, cpu):
    if server.poll() is not None or any(not job.is_alive() for job in jobs):
        raise RuntimeError('Service or a batch worker exited early')
    tids = [int(p.name) for p in Path(f'/proc/{server.pid}/task').iterdir()]
    tids.extend(job.pid for job in jobs)
    for tid in tids:
        if task_enabled(tid) != partial or os.sched_getaffinity(tid) != {cpu}:
            raise RuntimeError(f'unexpected scheduler or affinity for thread {tid}')
    return (SCX / 'root/ops').read_text().strip() if partial else ''


def connect(client, server, path):
    deadline = time.monotonic() + 5
    while True:
        try:
            client.connect(path)
            break
        except (FileNotFoundError, ConnectionRefusedError):
            if server.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError('Service startup failed')
            time.sleep(.01)
    client.settimeout(2)


def initialize_redis(client):
    client.sendall(b'SET item ' + VALUE + b'\r\n')
    if client.recv(5, socket.MSG_WAITALL) != b'+OK\r\n':
        raise RuntimeError('Redis key initialization failed')


def drive(client, seconds, rate, snapshot, on_window=None, on_start=None, windows_per_s=1, stamps=None,
          *, request=GET, reply=REPLY, on_backlog=None):
    # Pipeline on a fixed clock. Deadlines continue advancing during slow replies.
    total = seconds * rate
    if windows_per_s < 1 or rate % windows_per_s:
        raise ValueError('each sample must cover a whole number of requests')
    window_size = rate // windows_per_s
    window_count = seconds * windows_per_s
    base = time.monotonic_ns()
    if on_start:
        on_start(base)
    sent = []
    received = []
    pending = b''
    checkpoints = [snapshot()]
    window = 1
    last_queue = checkpoints[0]
    while len(received) < total:
        now = time.monotonic_ns() - base
        if now > (seconds + 2) * 10**9:
            raise TimeoutError(f'completed {len(received)} of {total} requests')
        if on_backlog and base + now - last_queue[0] >= 20_000_000:
            current = snapshot()
            count = len(sent) - len(received)
            oldest = current[0] - base - sent[len(received)] if count else 0
            on_backlog(last_queue, current, count, oldest)
            last_queue = current
        due = len(sent) * 10**9 // rate
        # A full request queue can coincide with replies waiting for us.
        # Drain the socket before sending again, retaining the original deadlines.
        backpressure = False
        if len(sent) < total and now >= due and len(sent) > len(received):
            _, writable, _ = select.select([], [client], [], 0)
            backpressure = not writable
        if len(sent) < total and now >= due and not backpressure:
            client.sendall(request)
            sent.append(time.monotonic_ns() - base)
            due = len(sent) * 10**9 // rate
        timeout = max(0, (due - (time.monotonic_ns() - base)) / 10**9)
        if len(sent) == total:
            timeout = .05
        if backpressure:
            readable, _, _ = select.select([client], [client], [], .05)
        else:
            readable, _, _ = select.select([client], [], [], timeout)
        if readable:
            chunk = client.recv(65536)
            stamp = time.monotonic_ns() - base
            if not chunk:
                raise RuntimeError('service disconnected')
            pending += chunk
            count, remaining = divmod(len(pending), len(reply))
            if pending[:count * len(reply)] != reply * count or len(received) + count > len(sent):
                raise RuntimeError('invalid service response')
            received.extend([stamp] * count)
            pending = pending[len(pending) - remaining:]
        if (len(checkpoints) < window_count and
                (time.monotonic_ns() - base) * windows_per_s >= len(checkpoints) * 10**9):
            checkpoints.append(snapshot())
        # Publish only complete windows. The controller runs in a separate
        # process so attach/detach never blocks the request clock.
        if (on_window and window < len(checkpoints) and len(received) >= window * window_size):
            first, last = checkpoints[window - 1:window + 1]
            elapsed_ns = last[0] - first[0]
            indices = range((window - 1) * window_size, window * window_size)
            latency = [received[i] - i * 10**9 // rate for i in indices]
            index = {'second': window - 1} if windows_per_s == 1 else {'interval': window - 1}
            if stamps is not None:
                dwell = [stamps[2 * i + 1] - stamps[2 * i] for i in indices]
                index['proxy_p99_ms'] = p99_ms(dwell)
                index['residual_p99_ms'] = p99_ms([t - d for t, d in zip(latency, dwell)])
            on_window(dict(**index, p99_ms=p99_ms(latency),
                           wait_fraction=(last[2] - first[2]) / elapsed_ns,
                           blocks_per_s=(last[1] - first[1]) * 1e9 / elapsed_ns,
                           sampled_ns=last[0]))
            window += 1
    if pending or len(checkpoints) != window_count:
        raise RuntimeError('incomplete reply or missing measurement window')
    remaining = seconds - (time.monotonic_ns() - base) / 10**9
    if remaining > 0:
        time.sleep(remaining)
    checkpoints.append(snapshot())
    return sent, received, checkpoints


# 非空样本按纳秒记录，按最近秩选取 P99 后转换成毫秒，不进行插值。
def p99_ms(values):
    return sorted(values)[math.ceil(.99 * len(values)) - 1] / 1e6


# 端到端延迟以计划发出时刻为起点，而非实际发出时刻，避免漏算客户端已经积累的排队时间。
def summarize(sent, received, checkpoints, rate, log, stamps=None, base=0, service='redis'):
    rows = [(i * 10**9 // rate, start, stop)
            for i, (start, stop) in enumerate(zip(sent, received))]
    with gzip.open(log.with_suffix('.csv.gz'), 'wt') as trace:
        extra = ',arrived_ns,released_ns' if stamps is not None else ''
        trace.write('planned_ns,sent_ns,reply_ns' + extra + '\n')
        for i, (plan, start, stop) in enumerate(rows):
            times = ''
            if stamps is not None:
                times = f',{stamps[2 * i] - base},{stamps[2 * i + 1] - base}'
            trace.write(f'{plan},{start},{stop}{times}\n')

    def metrics(data, first, last):
        elapsed = (last[0] - first[0]) / 1e9
        latency = [stop - plan for plan, start, stop in data]
        return dict(requests=len(data), p99_ms=p99_ms(latency),
                    wire_p99_ms=p99_ms([stop - start for plan, start, stop in data]),
                    send_lag_p99_ms=p99_ms([start - plan for plan, start, stop in data]),
                    late_2ms=sum(value > 2000000 for value in latency),
                    elapsed_s=elapsed, blocks_per_s=(last[1] - first[1]) / elapsed,
                    **{f'{service}_wait_ns': last[2] - first[2], f'{service}_slices': last[3] - first[3]})

    with log.open('x') as stream:
        for i, (first, last) in enumerate(zip(checkpoints, checkpoints[1:])):
            window = rows[i * rate:(i + 1) * rate]
            print(json.dumps(dict(second=i, **metrics(window, first, last))), file=stream)
    return metrics(rows, checkpoints[0], checkpoints[-1])


def run_redis(args, cpus, group, partial, log, on_window=None, scenario=None):
    return run_service(args, cpus, group, partial, log, on_window, scenario, 'redis')


def run_service(args, cpus, group, partial, log, on_window, scenario, service):
    cpu = cpus[0]
    context = mp.get_context('fork')
    counters = [context.RawValue('Q', 0) for _ in range(args.workers)]
    jobs = []
    initial = os.sched_getaffinity(0)
    with tempfile.TemporaryDirectory(prefix='oe-redis-') as directory:
        path = directory + '/service.sock'
        if service == 'http':
            from http_service import REQUEST, REPLY as HTTP_REPLY
            cmd = [sys.executable, str(Path(__file__).with_name('http_service.py')), path]
            protocol = dict(request=REQUEST, reply=HTTP_REPLY)
        elif service == 'redis':
            cmd = [args.redis_server, '--port', '0', '--unixsocket', path,
                   '--unixsocketperm', '700', '--dir', directory, '--save', '',
                   '--appendonly', 'no', '--daemonize', 'no', '--loglevel', 'warning']
            protocol = {}
        else:
            raise ValueError('unknown service')
        server = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                  preexec_fn=lambda: join_workload(cpu, group, partial))
        try:
            with socket.socket(socket.AF_UNIX) as client:
                connect(client, server, path)
                if service == 'redis':
                    initialize_redis(client)
                for count in counters:
                    job = context.Process(target=compute, args=(cpu, group, partial, count,
                                                               args.seconds + args.warmup + 15))
                    job.start()
                    jobs.append(job)
                if scenario:
                    scenario.prepare(server.pid, jobs, group, partial)
                os.sched_setaffinity(0, {args.client_cpu})
                stat = Path(f'/proc/{server.pid}/schedstat')

                def snapshot():
                    runtime, wait, slices = map(int, stat.read_text().split())
                    return time.monotonic_ns(), sum(c.value for c in counters), wait, slices

                drive(client, args.warmup, args.rate, snapshot, **protocol)
                ops = check_workers(server, jobs, partial, cpu)
                if any(c.value == 0 for c in counters):
                    raise RuntimeError('batch work failed to start')
                if scenario:
                    scenario.ready(ops)
                    with scenario.connection(client) as endpoint:
                        samples = drive(endpoint, args.seconds, args.rate, snapshot, on_window,
                                        scenario.start, scenario.windows_per_s, scenario.stamps,
                                        on_backlog=getattr(scenario, 'on_backlog', None), **protocol)
                    scenario.finish(samples[2])
                    samples = (samples[0], samples[1], samples[2][::scenario.windows_per_s])
                else:
                    samples = drive(client, args.seconds, args.rate, snapshot, on_window, **protocol)
                expected = getattr(scenario, 'final_partial', partial)
                if getattr(args, 'backlog', None) == 'protect':
                    # A recovery may still be draining at measurement end.
                    expected = (SCX / 'state').read_text().strip() == 'enabled'
                final_ops = check_workers(server, jobs, expected, cpu)
                if on_window is None and final_ops != ops:
                    raise RuntimeError('active scheduler changed')
        finally:
            os.sched_setaffinity(0, initial)
            for job in jobs:
                job.terminate()
                job.join(timeout=1)
                if job.is_alive():
                    job.kill()
                    job.join()
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    trace = dict(stamps=scenario.stamps, base=scenario.base.value) if scenario else {}
    return dict(worker_ops=final_ops, **summarize(*samples, args.rate, log, service=service, **trace))
