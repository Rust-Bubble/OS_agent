"""Run an external application publisher against the ordinary offline agent CLI."""
import argparse
import json
from pathlib import Path
import sys

from benchmark import ROOT, running, workload_group
from oeagent.linux import doctor
from oeagent.scx import task_enabled
from redis_interference import Interference
from redis_load import run_service
from redis_schedule import plan


def publish_json(path, report):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(report))
    pending.replace(path)


# 应用侧独立发布完成窗口和积压信息；控制器读的是外部报告，而非直接调用负载内部状态。
class Publisher(Interference):
    def __init__(self, args, group):
        super().__init__(args, None)
        self.group = group
        self.last = None
        self.path = args.out / 'application.json'
        self.queue_path = args.out / 'backlog.json'
        self.queue_samples = []
        self.on_backlog = self.publish_backlog if args.backlog else None

    def publish_backlog(self, start, end, pending, oldest_ns):
        # schedstat can charge a wait that began before this short window.
        wait = min(1., (end[2] - start[2]) / (end[0] - start[0]))
        report = dict(cgroup_inode=self.group.stat().st_ino, start_ns=start[0], end_ns=end[0],
                      pending=pending, oldest_ns=oldest_ns, wait_fraction=wait)
        publish_json(self.queue_path, report)
        self.queue_samples.append(dict(report=report, wait_start=start[2], wait_end=end[2]))

    def barrier(self, message):
        if message['event'] == 'bind':
            self.tid = message['tid']
        if message['event'] == 'finish':
            (self.args.out / 'finish.json').write_text(json.dumps(message))
            if self.on_backlog:
                with (self.args.out / 'backlog.jsonl').open('x') as log:
                    for row in self.queue_samples:
                        print(json.dumps(row), file=log)

    def publish(self, sample):
        start = self.last
        self.last = sample['sampled_ns']
        if start is None:
            return
        report = dict(cgroup_inode=self.group.stat().st_ino, start_ns=start, end_ns=self.last,
                      requests=self.args.rate // self.windows_per_s, p99_ms=sample['p99_ms'],
                      progress_per_s=sample['blocks_per_s'], wait_fraction=sample['wait_fraction'])
        publish_json(self.path, report)
        record = dict(interval=sample['interval'], report=report, enabled=task_enabled(self.tid))
        with (self.args.out / 'reports.jsonl').open('a') as log:
            print(json.dumps(record), file=log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arm', required=True, choices=['default', 'throughput', 'latency', 'rules', 'feedback'])
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seed', type=int)
    parser.add_argument('--service', choices=('redis', 'http'), default='redis')
    parser.add_argument('--backlog', choices=['observe', 'protect'])
    parser.add_argument('--transfer', type=Path)
    parser.add_argument('--feedback-memory', type=Path)
    parser.add_argument('--target-ms', type=float, default=2.5)
    parser.add_argument('--min-progress', type=float, default=13500)
    parser.set_defaults(cpu=0, client_cpu=2, rate=3500, sample_hz=5, workers=2,
                        redis_server='redis-server', phase_seconds=4, seconds=12, warmup=2, proxy_us=None)
    args = parser.parse_args()
    if args.backlog == 'protect' and args.arm != 'feedback':
        parser.error('backlog protection requires the feedback arm')
    if args.transfer and args.arm != 'feedback':
        parser.error('--transfer requires the feedback arm')
    if args.feedback_memory and args.arm != 'feedback':
        parser.error('--feedback-memory requires the feedback arm')
    args.episodes = plan(args.phase_seconds, 4000, 20, args.seed)
    env = doctor()
    if env['sched_ext_state'] != 'disabled':
        parser.error('need an idle sched_ext kernel')
    args.out.mkdir(parents=True, exist_ok=False)
    with workload_group(True) as group:
        publisher = Publisher(args, group)
        cmd = [sys.executable, '-m', 'oeagent', 'run', '--offline', '--backend', 'scx',
               '--config', str(ROOT / 'configs/partial.json'), '--cpus', str(args.cpu),
               '--cgroup', str(group), '--interval', '.1', '--samples', '0']
        if args.arm == 'feedback':
            cmd.extend(['--feedback', str(publisher.path.resolve()), '--target-ms', str(args.target_ms),
                        '--min-progress', str(args.min_progress)])
            if args.backlog == 'protect':
                cmd.extend(['--backlog', str(publisher.queue_path.resolve())])
            if args.transfer:
                frozen = args.out / 'transfer.json'
                frozen.write_bytes(args.transfer.read_bytes())
                cmd.extend(['--transfer', str(frozen.resolve())])
            if args.feedback_memory:
                cmd.extend(['--feedback-memory', str(args.feedback_memory.resolve())])
                if args.feedback_memory.exists():
                    (args.out / 'prior.json').write_bytes(args.feedback_memory.read_bytes())
        elif args.arm != 'rules':
            cmd.extend(['--fixed', args.arm])
        info = dict(args=vars(args), environment=env, cmd=cmd, cgroup_inode=group.stat().st_ino)
        (args.out / 'environment.json').write_text(json.dumps(info, default=str, indent=2))
        with running(cmd, args.out / 'agent.jsonl'):
            result = run_service(args, [args.cpu], group, args.arm != 'default',
                                 args.out / 'windows.jsonl', publisher.publish, publisher, args.service)
    if doctor()['sched_ext_state'] != 'disabled':
        raise RuntimeError('scheduler not restored')
    if args.feedback_memory and args.feedback_memory.exists():
        (args.out / 'memory.json').write_bytes(args.feedback_memory.read_bytes())
    result['restored'] = True
    (args.out / 'complete.json').write_text(json.dumps(result, indent=2))
    print(args.arm, result['p99_ms'], result['blocks_per_s'], flush=True)


if __name__ == '__main__':
    main()
