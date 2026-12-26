"""Compare trial counts on recurring and changing CRC32 workloads on an idle host."""
import argparse
import json
import multiprocessing as mp
import os
from pathlib import Path
import resource
import subprocess
import sys
import time

from goal_trial import ROOT, SCX, worker, workload_group


# 生成实验的空闲阶段序列，用重复及变化的负载检验历史试探何时可复用。
def idle_sequence():
    if (SCX / 'state').read_text().strip() != 'disabled':
        raise RuntimeError('sched_ext is occupied')
    return int((SCX / 'enable_seq').read_text())


def exercise(root, name, arm, size, entry='goal', case='unmet'):
    folder = root / name
    folder.mkdir()
    start = idle_sequence()
    ready, stop = mp.Event(), mp.Event()
    history = root / (arm + '.json')
    before = history.read_bytes() if history.exists() else None
    with workload_group(True) as group:
        child = mp.Process(target=worker, args=(group, case, folder, ready, stop, size))
        child.start()
        try:
            if not ready.wait(3):
                raise RuntimeError('worker startup failed')
            cpu = min(os.sched_getaffinity(child.pid))
            cmd = [sys.executable, '-B', '-m', 'oeagent', entry, '--offline', '--cgroup', str(group),
                   '--target-ms', '10', '--min-progress', '1000000000', '--samples', '10',
                   '--interval', '.1', '--sampling', 'adaptive', '--feedback', str(folder / 'application.json')]
            if entry == 'run':
                cmd.extend(['--backend', 'scx', '--cpus', str(cpu), '--config', 'configs/partial.json'])
            elif case != 'observe':
                cmd.append('--apply')
            if arm != 'plain':
                cmd.extend(['--feedback-memory' if arm == 'memory' else '--learning', str(history)])
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            begin = time.monotonic()
            with (folder / 'agent.jsonl').open('x') as log:
                subprocess.run(cmd, cwd=ROOT, stdout=log, check=True, timeout=12)
            elapsed = time.monotonic() - begin
            used = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu_s = used.ru_utime + used.ru_stime - usage.ru_utime - usage.ru_stime
        finally:
            stop.set()
            child.join(2)
            if child.is_alive():
                child.terminate()
                child.join()
        if child.exitcode:
            raise RuntimeError('worker failed')
    end = idle_sequence()
    after = history.read_bytes() if history.exists() else None
    if case in ('observe', 'interrupt') and before != after:
        raise RuntimeError('unexpected learning from incomplete evidence')
    info = dict(cmd=cmd, block_mib=size, arm=arm, case=case, start=start, end=end,
                history=json.loads(after) if after else None, cpu_s=cpu_s, elapsed_s=elapsed)
    (folder / 'trial.json').write_text(json.dumps(info))
    print(name, size, end-start, round(cpu_s, 3), flush=True)


def chat_check(root):
    folder = root / 'chat'
    folder.mkdir()
    ready, stop = mp.Event(), mp.Event()
    start = idle_sequence()
    history = folder / 'history.json'
    with workload_group(True) as group:
        child = mp.Process(target=worker, args=(group, 'chat', folder, ready, stop))
        child.start()
        try:
            if not ready.wait(3):
                raise RuntimeError('chat worker startup failed')
            cmd = [sys.executable, '-B', '-m', 'oeagent', 'chat', '--offline', '--cgroup', str(group),
                   '--feedback', str(folder / 'application.json'), '--learning', str(history), '--samples', '8']
            lines = ['/goal 10 1000000000', '/apply', '/result', '/exit']
            with (folder / 'terminal.log').open('x') as log, subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=log, cwd=ROOT, text=True) as client:
                try:
                    for line in lines:
                        if line == '/apply' and history.exists():
                            raise RuntimeError('read-only preview wrote history')
                        print(line, file=client.stdin, flush=True)
                        if line in lines[:2]:
                            time.sleep(2)
                    client.wait(timeout=6)
                finally:
                    if client.poll() is None:
                        client.terminate()
        finally:
            stop.set()
            child.join(2)
            if child.is_alive():
                child.terminate()
                child.join()
    transcript = (folder / 'terminal.log').read_text()
    if child.exitcode or client.returncode or '置信分' not in transcript or '已恢复默认调度' not in transcript:
        raise RuntimeError('chat preview or application failed')
    info = dict(cmd=cmd, lines=lines, start=start, end=idle_sequence())
    (folder / 'trial.json').write_text(json.dumps(info))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    root = parser.parse_args().out.resolve()
    root.mkdir(parents=True)
    initial = idle_sequence()
    exercise(root, 'observe', 'learn', 1, case='observe')
    exercise(root, 'interrupt', 'learn', 1, case='interrupt')
    arms = ['plain', 'memory', 'learn']
    for i, size in enumerate([1, 1, 1, 4, 4, 4, 1, 4, 1, 4]):
        for arm in arms[i % 3:] + arms[:i % 3]:
            exercise(root, f'{i:02d}-{arm}', arm, size, 'run' if i % 2 else 'goal')
    chat_check(root)
    (root / 'complete.json').write_text(json.dumps(dict(kernel=os.uname().release, initial=initial,
                                                        final=idle_sequence(), restored=True)))


if __name__ == '__main__':
    main()
