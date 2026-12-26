"""从配对测量中选择 Redis 唤醒策略，并在线跟踪效果。"""
import math
from statistics import median


ARMS = ('default', 'target', 'head')
PROFILES = {'default': 'default', 'target': 'latency', 'head': 'throughput'}


def context(info):
    """以负载参数和运行环境识别可复用的校准结果。"""
    args = info['args']
    keys = ('rate', 'workers', 'cpu', 'client_cpu', 'control_cpu', 'proxy_cpu', 'proxy_us',
            'period_us', 'blocks', 'sample_hz', 'phase_seconds', 'warmup')
    inputs = ('extensions/oe-scx', 'extensions/oe_service.bpf.o', 'configs/partial.json',
              'experiments/redis_proxy.py', 'experiments/redis_schedule.py')
    return dict(workload={k: args[k] for k in keys}, randomized=args['seed'] is not None,
                kernel=info['environment']['kernel'], os=info['environment']['os_release'],
                redis=info['redis'], hashes={k: info['sha256'][k] for k in inputs})


# 每轮的延迟和吞吐均须达标，且至少三分之二的轮次比原生调度降低 10% 的 P99。
def select(history, current, target, floor):
    """选择多轮优于原生调度且同时满足延迟和吞吐目标的策略。"""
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
        # 每轮分别与同一轮的原生基线比较，再统计延迟改善的轮数。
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
    """保持实测胜出的模式，本轮已淘汰的模式留到后续运行再评估。"""
    api_version = 1

    def __init__(self, choice, target, floor, hz):
        self.choice, self.target, self.floor, self.hz = choice, target, floor, hz
        self.windows = []
        self.bad_seconds = 0

    # 代理延迟超标时，用扣除代理耗时后的 P99 评估调度策略。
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
        # 调度统计可能把上个窗口开始的等待记入本窗口。
        if proxy > self.target:
            residual = data.get('residual_p99_ms', math.nan)
            if not 0 < residual <= p99:
                return 'default', 'invalid proxy observations'
            # 扣除代理耗时后已达标，保留策略并清空连续退化记录。
            if residual <= self.target:
                self.windows.clear()
                self.bad_seconds = 0
                return active, 'external delay within residual budget'
            p99 = residual
        if active == 'throughput' and wait >= .01 and p99 > self.target:
            return self.choice['fallback'], 'queued service missed target'
        # 短窗口与相同时长的原生调度窗口对比。
        # 连续两秒退化时卸载当前调度器。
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
