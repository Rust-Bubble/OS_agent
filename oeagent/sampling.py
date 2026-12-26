"""Rolling cgroup observations and contention-aware per-thread wake detection."""
from dataclasses import asdict
import os
import time

from .core import Sample
from .linux import ProcSensor
from .workloads import Features, group_features, group_snapshot


def add_sampling(parser):
    parser.add_argument('--sampling', choices=('standard', 'lean', 'adaptive'), default='standard',
                        help='工作组采样模式，lean 复用相邻快照，adaptive 另识别低占用唤醒线程')


# TID 可被复用，必须同时匹配线程启动时间，才能用两次快照相减计算主动切换次数。
def light_wakers(first, last, hz):
    """Count repeated sleeps on individual low-CPU threads, allowing one tick of rounding."""
    elapsed = last[0] - first[0]
    count = 0
    if elapsed <= 0:
        return 0
    for tid, (start, cpu, switches, _) in last[2].items():
        old = first[2].get(tid)
        if not old or old[0] != start:
            continue
        sleeps = switches - old[2]
        ticks = cpu - old[1]
        if sleeps >= max(2, 15 * elapsed) and 0 <= ticks <= 1 + .10 * hz * elapsed:
            count += 1
    return count


class RollingSensor(ProcSensor):
    def __init__(self, registry, cpus, cgroup, mode):
        super().__init__(registry, cpus, cgroup)
        self.mode = mode
        self.previous = None
        self.hz = os.sysconf('SC_CLK_TCK')

    # 两个窗口足够接近才复用上一窗口的终点，否则重新取起点，以免把采样间隙算作负载。
    def sample(self, interval):
        first = self.previous
        # Avoid attributing a long pause or a scheduler reload to the next window.
        if first is None or time.monotonic() - first[0] > interval / 4:
            first = group_snapshot(self.group)
        started = time.monotonic()
        time.sleep(interval)
        late = max(0., time.monotonic() - started - interval)
        last = group_snapshot(self.group)
        self.previous = last
        features = group_features(first, last)
        extras = self.registry.read()
        extras['workload_features'] = asdict(features)
        if self.mode == 'adaptive':
            extras['light_wakers'] = light_wakers(first, last, self.hz)
        return Sample(min(1., features.cores / len(self.cpus)), features.cpu_wait, late * 1000, extras)


def make_sensor(args, registry, cpus):
    mode = getattr(args, 'sampling', 'standard')
    if mode == 'standard':
        return ProcSensor(registry, cpus, args.cgroup)
    return RollingSensor(registry, cpus, args.cgroup, mode)


class WakeSkill:
    """Protect small sleepers hidden in a busy group, below the group-wide wake threshold."""
    api_version = 1

    def __init__(self, fallback):
        self.fallback = fallback
        self.origin = 'rules'

    def decide(self, sample):
        features = Features(**sample.extras['workload_features'])
        wakers = sample.extras['light_wakers']
        if (wakers and features.cores >= .7 and features.cpu_wait >= .10
                and features.io_wait < .15 and features.voluntary < 60):
            self.origin = 'thread_wake'
            return 'latency', f'CPU 争用，发现 {wakers} 个低占用反复唤醒线程'
        result = self.fallback.decide(sample)
        self.origin = getattr(self.fallback, 'origin', 'rules')
        return result
