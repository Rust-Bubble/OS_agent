"""Select a Redis wake policy from paired measurements, then guard it online."""
import math
from statistics import median


ARMS = ('default', 'target', 'head')
PROFILES = {'default': 'default', 'target': 'latency', 'head': 'throughput'}


def context(info):
    """Match workload shape, not the schedule or the outcome of the next run."""
    args = info['args']
    keys = ('rate', 'workers', 'cpu', 'client_cpu', 'control_cpu', 'proxy_cpu', 'proxy_us',
            'period_us', 'blocks', 'sample_hz', 'phase_seconds', 'warmup')
    inputs = ('extensions/oe-scx', 'extensions/oe_service.bpf.o', 'configs/partial.json',
              'experiments/redis_proxy.py', 'experiments/redis_schedule.py')
    return dict(workload={k: args[k] for k in keys}, randomized=args['seed'] is not None,
                kernel=info['environment']['kernel'], os=info['environment']['os_release'],
                redis=info['redis'], hashes={k: info['sha256'][k] for k in inputs})


# 先检查上下文和种子，再逐对比较；多数轮次延迟改善还不够，每轮的尾延迟和吞吐也必须达标。
def select(history, current, target, floor):
    """Require repeated paired gains over native and protect both objectives."""
    native = dict(initial='default', fallback='default')
    if history is None:
        return dict(native, reason='no calibration')
    if history.get('version') != 1 or history['context'] != current:
        return dict(native, reason='calibration mismatch')
    pairs = history['pairs']
    seeds = [row['seed'] for row in pairs]
    if any(type(s) is not int for s in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError('need distinct calibration seeds')
    if len(pairs) < 3:
        return dict(native, reason='insufficient pairs')
    for pair in pairs:
        for arm in ARMS:
            for key in ('p99_ms', 'blocks_per_s', 'window_p90_ms'):
                x = pair[arm][key]
                if type(x) not in (int, float) or not math.isfinite(x) or x <= 0:
                    raise ValueError('invalid calibration measurement')
    eligible = []
    for arm in ARMS[1:]:
        wins = sum(r[arm]['p99_ms'] <= .9 * r['default']['p99_ms'] for r in pairs)
        if (wins * 3 >= 2 * len(pairs) and
                all(r[arm]['p99_ms'] <= target and r[arm]['blocks_per_s'] >= floor for r in pairs)):
            eligible.append(arm)
    if not eligible:
        return dict(native, reason='no repeatable gain within objectives')
    best = min(eligible, key=lambda a: median(r[a]['p99_ms'] for r in pairs))
    return dict(initial=PROFILES[best], reason='paired latency gain within objectives',
                fallback='latency' if 'target' in eligible else 'default',
                native_window_ms=median(r['default']['window_p90_ms'] for r in pairs))


class ChoiceSkill:
    """Keep a proven winner. Never retry a rejected mode during this run."""
    api_version = 1

    def __init__(self, choice, target, floor, hz):
        self.choice, self.target, self.floor, self.hz = choice, target, floor, hz
        self.windows = []
        self.bad_seconds = 0

    # 代理延迟超标时单看端到端 P99 会误判；使用有效的剩余延迟判断调度能否改善问题。
    def decide(self, sample):
        data = sample.extras['service']
        active = data['active']
        if active == 'default':
            return active, 'retain native scheduling'
        p99, batch, wait = (data[k] for k in ('p99_ms', 'blocks_per_s', 'wait_fraction'))
        proxy = data.get('proxy_p99_ms', 0)
        if not (math.isfinite(p99) and 0 < p99 and math.isfinite(batch) and batch >= 0
                and math.isfinite(wait) and wait >= 0 and 0 <= proxy <= p99):
            return 'default', 'invalid observations'
        # schedstat can charge wait that began before this window.
        if proxy > self.target:
            residual = data.get('residual_p99_ms', math.nan)
            if not 0 < residual <= p99:
                return 'default', 'invalid proxy observations'
            if residual <= self.target:
                self.windows.clear()
                self.bad_seconds = 0
                return active, 'external delay within residual budget'
            p99 = residual
        if active == 'throughput' and wait >= .01 and p99 > self.target:
            return self.choice['fallback'], 'queued service missed target'
        # Compare like-sized short windows with the native short-window reference.
        # Two consecutive seconds of sustained regression trigger a real detach.
        self.windows.append((p99, batch))
        if len(self.windows) == self.hz:
            latency, progress = zip(*self.windows)
            self.windows.clear()
            bad = (median(latency) > 1.2 * self.choice['native_window_ms'] or
                   sum(progress) / self.hz < self.floor)
            self.bad_seconds = self.bad_seconds + 1 if bad else 0
            if self.bad_seconds >= 2:
                return 'default', 'sustained regression or insufficient progress'
        return active, 'retain measured winner'

    def confirmed(self, decision):
        if decision['action'] == 'switch':
            self.windows.clear()
            self.bad_seconds = 0
