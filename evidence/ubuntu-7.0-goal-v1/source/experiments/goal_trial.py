"""Bounded integration test for the public goal CLI on a dedicated Linux host."""
import argparse
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time
import zlib

from benchmark import ROOT, workload_group
from oeagent.linux import SCX
from oeagent.scx import join_partial, task_enabled


def worker(group, case, folder, ready, stop):
    (group / 'cgroup.procs').write_text(str(os.getpid()))
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    if case != 'observe':
        join_partial()
    data = bytes(1024 * 1024)
    path = folder / 'application.json'
    schedstat = Path('/proc/self/schedstat')
    deadline = time.monotonic() + 15
    interrupted = False
    with (folder / 'reports.jsonl').open('x') as log:
        while not stop.is_set() and time.monotonic() < deadline:
            before = int(schedstat.read_text().split()[1])
            start = time.monotonic_ns()
            durations = []
            while True:
                t = time.monotonic_ns()
                zlib.crc32(data)
                end = time.monotonic_ns()
                durations.append(end - t)
                if end - start >= 50000000:
                    break
            waited = int(schedstat.read_text().split()[1]) - before
            if case == 'interrupt' and task_enabled(os.getpid()):
                interrupted = True
                path.unlink(missing_ok=True)
            if case != 'system' and not interrupted:
                n = len(durations)
                report = dict(cgroup_inode=group.stat().st_ino, start_ns=start, end_ns=end,
                              requests=n, p99_ms=sorted(durations)[math.ceil(.99*n)-1]/1e6,
                              progress_per_s=n*1e9/(end-start), wait_fraction=min(1., waited/(end-start)))
                print(json.dumps(report), file=log, flush=True)
                pending = path.with_suffix('.tmp')
                pending.write_text(json.dumps(report))
                pending.replace(path)
            ready.set()


def exercise(case, folder, transfer):
    folder.mkdir()
    ready, stop = mp.Event(), mp.Event()
    with workload_group(True) as group:
        child = mp.Process(target=worker, args=(group, case, folder, ready, stop))
        child.start()
        try:
            if not ready.wait(3):
                raise RuntimeError('workload startup failed')
            cmd = [sys.executable, '-B', '-m', 'oeagent', 'goal', '--offline', '--cgroup', str(group),
                   '--target-ms', '10', '--min-progress', '1000000000' if case in ('interrupt', 'unmet') else '100',
                   '--interval', '.1', '--samples', '8']
            if case != 'system':
                cmd.extend(['--feedback', str(folder / 'application.json')])
            if case == 'observe':
                with (folder / 'refused.jsonl').open('x') as log:
                    denied = subprocess.run(cmd + ['--apply'], cwd=ROOT, stdout=log,
                                            stderr=subprocess.PIPE, text=True, timeout=12)
                if denied.returncode != 2 or 'SCHED_EXT' not in denied.stderr:
                    raise RuntimeError('expected refusal for a non-participating thread')
            else:
                cmd.append('--apply')
            if case == 'full' and transfer:
                cmd.extend(['--transfer', str(transfer.resolve())])
            if case == 'interrupt':
                cmd.extend(['--feedback-memory', str(folder / 'memory.json')])
            (folder / 'command.json').write_text(json.dumps(cmd))
            with (folder / 'agent.jsonl').open('x') as log:
                subprocess.run(cmd, cwd=ROOT, stdout=log, check=True, timeout=12)
        finally:
            stop.set()
            child.join(2)
            if child.is_alive():
                child.terminate()
                child.join()
        if child.exitcode or (folder / 'memory.json').exists():
            raise RuntimeError('unexpected worker failure or persisted interruption')
    if (SCX / 'state').read_text().strip() != 'disabled':
        raise RuntimeError('scheduler not restored')
    rows = [json.loads(line) for line in (folder / 'agent.jsonl').read_text().splitlines()]
    summary = rows[-1]
    expected = 'met' if case in ('observe', 'full') else 'unknown'
    if case == 'unmet':
        expected = 'missed'
        if not any(r.get('measured') and r['measured']['policy'] == 'throughput' for r in rows):
            raise RuntimeError('missing post-switch measurements')
    if summary['outcome']['status'] != expected or summary['restored'] != (None if case == 'observe' else True):
        raise RuntimeError(f'unexpected result for {case}: {summary}')
    if case == 'system' and not any(r.get('enabled') == 1 for r in rows):
        raise RuntimeError('no real switch on system telemetry')
    if case == 'interrupt' and not any('interrupted' in r['reason'] for r in summary['rollbacks']):
        raise RuntimeError('missing rollback')
    print(case, json.dumps(summary), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--transfer', type=Path)
    args = parser.parse_args()
    if (SCX / 'state').read_text().strip() != 'disabled':
        raise RuntimeError('need an idle sched_ext host')
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    for case in ('observe', 'full', 'system', 'interrupt', 'unmet'):
        exercise(case, root / case, args.transfer)
    (root / 'complete.json').write_text(json.dumps(dict(kernel=os.uname().release, restored=True)))


if __name__ == '__main__':
    main()
