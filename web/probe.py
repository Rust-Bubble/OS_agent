"""Read Linux hardware and scheduler telemetry. Runs on the monitored host."""
import json
import os
import platform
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


def agent_status(proc=Path('/proc')):
    agents = []
    consoles = 0
    for process in proc.glob('[0-9]*'):
        if not read(process / 'comm').startswith('python'):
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
    if len(agents) != 1:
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
    print(json.dumps(snapshot()))
