"""Same-seed comparison of goal policies on real local HTTP/1.1 traffic."""
import argparse
from collections import Counter
import json
import multiprocessing as mp
import os
from pathlib import Path

from application_feedback import Publisher
from benchmark import workload_group
from oeagent.goal import add_goal_parser, run_goal
from oeagent.linux import SCX
from redis_load import run_service
from redis_schedule import plan


OBJECTIVES = {'latency': (2.5, 10500), 'progress': (15, 14000)}
ARMS = ('plain', 'memory', 'learn')


def sequence():
    if (SCX / 'state').read_text().strip() != 'disabled':
        raise RuntimeError('need an idle sched_ext host')
    return int((SCX / 'enable_seq').read_text())


def control(argv, folder, ready, stop):
    os.sched_setaffinity(0, {3})
    parser = argparse.ArgumentParser()
    add_goal_parser(parser.add_subparsers())
    args = parser.parse_args(argv)
    with (folder / 'agent.jsonl').open('x') as log:
        def emit(**event):
            print(json.dumps(event, ensure_ascii=False, allow_nan=False), file=log, flush=True)
            if event['event'] == 'sample':
                ready.set()

        run_goal(args, emit, stop=stop)


class HttpPublisher(Publisher):
    """Enroll only the benchmark's own workers between the two native checks."""
    def __init__(self, args, group, argv):
        super().__init__(args, group)
        ctx = mp.get_context('spawn')
        self.started = ctx.Event()
        self.stop = ctx.Event()
        self.agent = ctx.Process(target=control, args=(argv, args.out, self.started, self.stop))

    def ready(self, ops):
        tids = [int(t) for t in (self.group / 'cgroup.threads').read_text().split()]
        if ops or len(tids) != self.args.workers + 2:
            raise RuntimeError('unexpected HTTP worker group')
        for tid in tids:
            os.sched_setscheduler(tid, getattr(os, 'SCHED_EXT', 7), os.sched_param(0))
        self.agent.start()
        if not self.started.wait(6):
            raise RuntimeError('controller failed to take its first sample')

    def finish(self, checkpoints):
        super().finish(checkpoints)
        self.close()

    def close(self):
        if self.agent.pid is None:
            return
        self.stop.set()
        self.agent.join(8)
        if self.agent.is_alive():
            self.agent.terminate()
            self.agent.join(3)
            raise RuntimeError('controller shutdown timed out')
        if self.agent.exitcode:
            raise RuntimeError('controller failed')


# 配对比较使用相同种子生成 HTTP 负载，避免把请求序列差异误判为学习策略收益。
def exercise(root, objective, seed, arm):
    target, floor = OBJECTIVES[objective]
    folder = root / f'{objective}-{seed}-{arm}'
    folder.mkdir()
    history = root / f'{objective}-{arm}.json'
    start = sequence()
    # Keep the first two seconds free of bursts to observe post-switch windows.
    args = argparse.Namespace(out=folder, cpu=0, client_cpu=2, workers=2, seconds=6, warmup=1,
                              rate=3500, sample_hz=5, proxy_us=None, backlog=None, seed=seed,
                              episodes=plan(2, 4000, 20, seed)[1:], target_ms=target, min_progress=floor)
    with workload_group(True) as group:
        argv = ['goal', '--offline', '--apply', '--cgroup', str(group),
                '--sampling', 'adaptive', '--interval', '.1', '--samples', '200',
                '--feedback', str(folder / 'application.json'), '--target-ms', str(target),
                '--min-progress', str(floor)]
        if arm != 'plain':
            argv.extend(['--learning' if arm == 'learn' else '--feedback-memory', str(history)])
            if history.exists():
                (folder / 'prior.json').write_bytes(history.read_bytes())
        info = dict(args=vars(args), argv=argv, cgroup_inode=group.stat().st_ino, start=start)
        (folder / 'environment.json').write_text(json.dumps(info, default=str))
        publisher = HttpPublisher(args, group, argv)
        try:
            result = run_service(args, [0], group, False, folder / 'windows.jsonl',
                                 publisher.publish, publisher, 'http')
        finally:
            publisher.close()
    end = sequence()
    events = list(map(json.loads, (folder / 'agent.jsonl').read_text().splitlines()))
    if events[-1]['event'] != 'result' or not events[-1]['restored'] or not events[-1]['stopped']:
        raise RuntimeError('incomplete goal')
    if history.exists():
        (folder / 'history.json').write_bytes(history.read_bytes())
    result.update(restored=True, end=end)
    (folder / 'complete.json').write_text(json.dumps(result))
    counts = Counter(row['learning']['mode'] for row in events if 'learning' in row)
    print(folder.name, round(result['p99_ms'], 3), round(result['blocks_per_s']),
          events[-1]['switches'], dict(counts), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=31101)
    parser.add_argument('--pairs', type=int, default=5)
    args = parser.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True)
    initial = sequence()
    for i in range(args.pairs):
        for objective in OBJECTIVES:
            for arm in ARMS[i % 3:] + ARMS[:i % 3]:
                exercise(root, objective, args.seed + i, arm)
    summary = dict(initial=initial, final=sequence(), kernel=os.uname().release,
                   pairs=args.pairs, seed=args.seed, restored=True)
    (root / 'complete.json').write_text(json.dumps(summary))


if __name__ == '__main__':
    main()
