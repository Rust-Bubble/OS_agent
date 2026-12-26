"""Read Linux hardware and scheduler telemetry. Runs on the monitored host."""
import json
import os
import platform
import sys
import time
from pathlib import Path


def read(path):
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''


def cpu_times():
    times = {}
    for line in read('/proc/stat').splitlines():
        if line.startswith('cpu'):
            key, *fields = line.split()
            fields = [int(v) for v in fields[:8]]
            times[key] = (sum(fields), sum(fields[3:5]))
    return times



# 从日志尾部限量读取当前运行的完整事件行，使采样成本不随历史文件持续增长。
def decision_tail(stream):
    """Read complete lines from the current run, bounded independently of log size."""
    size = stream.seek(0, os.SEEK_END)
    offset = max(0, size - 512 * 1024)
    stream.seek(offset)
    rows = stream.read(size - offset).split(b'\n')[:-1]
    events = []
    if offset:
        rows = rows[1:]
    for line in rows:
        try:
            entry = json.loads(line, parse_constant=lambda _: None)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(entry, dict):
            continue
        kind = entry.get('event')
        if kind in ('ready', 'plan', 'interrupted', 'closed', 'result'):
            events.clear()
        if (kind == 'sample' and isinstance(entry.get('sample'), dict)
                and entry.get('source', 'live') == 'live' and entry.get('action')):
            events.append(entry)
    return events[-160:]


def read_status(process, path):
    # PID alone is insufficient after a crash and PID reuse.
    fields = (process / 'stat').read_bytes().rsplit(b')', 1)[1].split()
    if fields[0] == b'Z':
        return None
    with path.open('rb') as stream:
        updated = os.fstat(stream.fileno()).st_mtime
        data = json.loads(stream.read(512 * 1024 + 1))
    if (not isinstance(data, dict) or data.get('pid') != int(process.name)
            or data.get('start') != int(fields[19]) or data.get('mode') not in ('apply', 'observe')):
        return None
    events = data.get('events')
    if not isinstance(events, list) or not all(isinstance(e, dict) and e.get('event') == 'sample'
            and isinstance(e.get('sample'), dict) and e.get('action') for e in events):
        raise ValueError('invalid status events')
    return data['mode'], max(0, round(time.time() - updated, 1)), events[-160:]


def agent_status(proc=Path('/proc'), directory=Path('/run/oeagent')):
    agents = []
    reports = {}
    failed = False
    consoles = 0
    for process in proc.glob('[0-9]*'):
        if not read(process / 'comm').startswith('python'):
            continue
        try:
            path = directory / (process.name + '.json')
            report = read_status(process, path) if path.is_file() else None
        except FileNotFoundError:
            report = None
        except (OSError, ValueError, IndexError):
            failed = True
            report = None
        if report:
            pid = int(process.name)
            reports[pid] = report
            agents.append(dict(pid=pid, mode=report[0]))
            continue
        args = read(process / 'cmdline').split('\0')
        if '-m' not in args:
            continue
        start = args.index('-m') + 1
        if args[start:start+2] == ['oeagent', 'chat']:
            consoles += 1
            continue
        if args[start:start+2] not in (['oeagent', 'run'], ['oeagent', 'goal']):
            continue
        if any(arg.split('=')[0] == '--replay' for arg in args):
            continue
        apply = '--apply' in args or '--backend=scx' in args or any(
            a == '--backend' and b == 'scx' for a, b in zip(args, args[1:]))
        agents.append(dict(pid=int(process.name), mode='apply' if apply else 'observe'))
    status = dict(processes=agents, consoles=consoles, events=[])
    if failed:
        status['read_error'] = True
    if len(agents) != 1:
        return status
    report = reports.get(agents[0]['pid'])
    if report:
        status.update(age=report[1], events=report[2])
        return status
    # Only reopen an active Agent's regular JSONL output. Never consume a pipe or terminal.
    stdout = proc / str(agents[0]['pid']) / 'fd/1'
    try:
        if not os.readlink(stdout).endswith('.jsonl') or not stdout.is_file():
            return status
        with stdout.open('rb') as stream:
            metadata = os.fstat(stream.fileno())
            status['age'] = max(0, round(time.time() - metadata.st_mtime, 1))
            status['events'] = decision_tail(stream)
    except OSError:
        pass
    return status


# The experiment directory is supplied by the operator, never by the browser.
def result_file(path, limit, tail=False):
    if path.is_symlink() or not path.is_file():
        return b''
    with path.open('rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        if size > limit and not tail:
            raise ValueError('oversized result')
        stream.seek(max(0, size - limit))
        data = stream.read(limit)
    return data.partition(b'\n')[2] if size > limit else data


def metric(value):
    return type(value) in (float, int) and 0 <= value < 1e18


def measurements(row):
    values = {key: row[key] for key in (
        'p50_ms', 'p95_ms', 'p99_ms', 'qps', 'blocks_per_s', 'progress_per_s',
        'wait_ms', 'error_pct', 'wake_ms', 'misses', 'agent_cpu_pct',
    ) if metric(row.get(key))}
    elapsed = row.get('elapsed_s')
    if metric(elapsed) and elapsed and metric(row.get('requests')):
        values['qps'] = row['requests'] / elapsed
    if metric(row.get('wait_fraction')):
        values['wait_pct'] = row['wait_fraction'] * 100
    waits = [v for k, v in row.items() if k.endswith('_wait_ns') and metric(v)]
    if len(waits) == 1:
        values['wait_ms'] = waits[0] / 1e6
    start, end = row.get('usage_start', {}), row.get('usage_end', {})
    if all(metric(item.get(k)) for item in (start, end) for k in ('wall_ns', 'controller_ns')):
        wall = end['wall_ns'] - start['wall_ns']
        if wall > 0 and end['controller_ns'] >= start['controller_ns']:
            values['agent_cpu_pct'] = 100 * (end['controller_ns'] - start['controller_ns']) / wall
    return {k: v for k, v in values.items() if metric(v)}


# 仅检查显式指定的实验及其约定对照目录，不递归猜测哪些历史结果可配对。
def experiment(directory):
    """Read one run or a pair of explicitly named arms, never scan unrelated folders."""
    runs = []
    for folder in (directory, directory / 'default', directory / 'adaptive'):
        if folder.is_symlink():
            continue
        raw = result_file(folder / 'environment.json', 256 * 1024)
        if not raw:
            continue
        env = json.loads(raw)
        args = env['args']
        arm = args.get('arm', folder.name)
        if folder != directory and arm != folder.name:
            continue
        complete = result_file(folder / 'complete.json', 2 * 1024 * 1024)
        summary = measurements(json.loads(complete)) if complete else None
        stamp = (folder / 'environment.json').stat().st_mtime
        runs.append((stamp, folder, env, arm, summary))
        if folder == directory:
            break
    if not runs:
        return {'state': 'waiting'}
    stamp, folder, env, arm, summary = max(runs, key=lambda r: r[0])
    args = env['args']
    hz = args.get('sample_hz')
    target = args.get('target_ms')
    view = dict(arm=str(arm)[:48], started=int(stamp * 1000), summary=summary,
                target=target if metric(target) else None)
    if len(runs) == 2 and all(r[4] for r in runs):
        def setup(run):
            metadata = run[2]
            params = {k: v for k, v in metadata['args'].items() if k not in ('arm', 'out')}
            return params, metadata.get('sha256'), metadata.get('environment', {}).get('kernel')
        if setup(runs[0]) == setup(runs[1]):
            view['comparison'] = [r[4] for r in runs]
        else:
            view['mismatch'] = True
    # Completed runs have per-second windows. During collection the controller
    # flushes subsecond samples, so keep their distinct time base and semantics.
    points, switches = [], []
    updated = stamp
    for name in ('actions.jsonl', 'windows.jsonl'):
        path = folder / name
        data = result_file(path, 1024 * 1024, tail=True)
        if not data:
            continue
        updated = max(updated, path.stat().st_mtime)
        series = []
        for line in data.split(b'\n')[:-1]:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            row = record.get('sample', record)
            if not isinstance(row, dict):
                continue
            t = row.get('t')
            if metric(row.get('second')):
                t = row['second'] + 1
            elif metric(row.get('interval')) and metric(hz) and hz:
                t = (row['interval'] + 1) / hz
            if not metric(t):
                continue
            decision = record.get('decision', {})
            if decision.get('action') == 'switch' or decision.get('rollback'):
                switches.append(dict(t=t, active=str(decision.get('active', ''))[:48],
                                     rollback=bool(decision.get('rollback'))))
            values = measurements(row)
            if values:
                series.append(dict(t=t, **values))
        if series and (not points or summary is not None):
            points = series
    view.update(points=points[-240:], switches=switches[-160:],
                state='complete' if summary is not None else
                'stale' if time.time() - updated > 15 else 'collecting')
    return view

def snapshot():
    before = cpu_times()
    release = dict(line.split('=', 1) for line in read('/etc/os-release').splitlines() if '=' in line)
    info = dict(line.split(':', 1) for line in read('/proc/cpuinfo').split('\n\n')[0].splitlines() if ':' in line)
    cpu = {k.strip(): v.strip() for k, v in info.items()}
    mem = {line.split(':')[0]: int(line.split()[1]) for line in read('/proc/meminfo').splitlines() if ':' in line}
    pressure = {}
    for resource in ['cpu', 'memory', 'io']:
        for line in read('/proc/pressure/'+resource).splitlines():
            if line.startswith('some '):
                pressure[resource] = float(dict(kv.split('=') for kv in line.split()[1:])['avg10'])
    time.sleep(.25)
    usage = {}
    for key, (total, idle) in cpu_times().items():
        if key in before:
            prev_total, prev_idle = before[key]
            usage[key] = round(100*(1-(idle-prev_idle)/(total-prev_total)), 2) if total>prev_total else None
    return dict(host=platform.node(), system=release.get('PRETTY_NAME','').strip('"'),
                kernel=platform.release(), arch=platform.machine(), vendor=read('/sys/class/dmi/id/sys_vendor'),
                product=read('/sys/class/dmi/id/product_name'), model=cpu.get('model name') or cpu.get('Processor'),
                cpus=os.sysconf('SC_NPROCESSORS_ONLN'), online=read('/sys/devices/system/cpu/online'),
                usage=usage, pressure=pressure, load=os.getloadavg(), memory=mem.get('MemTotal'),
                available=mem.get('MemAvailable'), state=read('/sys/kernel/sched_ext/state'),
                seq=read('/sys/kernel/sched_ext/enable_seq'), ops=read('/sys/kernel/sched_ext/root/ops'),
                timestamp=int(time.time()*1000), agent=agent_status())


if __name__ == '__main__':
    host = snapshot()
    if len(sys.argv) == 2:
        try:
            host['performance'] = experiment(Path(sys.argv[1]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            host['performance'] = {'state': 'invalid'}
    print(json.dumps(host))
