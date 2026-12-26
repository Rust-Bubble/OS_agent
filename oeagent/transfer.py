"""借助其他运行记录评估吞吐试探的延迟风险。"""
import json
import math
from pathlib import Path


# 各特征单独设容差：速率用对数尺度，进度按应用目标归一化，
# 延迟保留毫秒单位。
LIMITS = dict(cores=.2, cpu_wait=.2, io_wait=.05, wake_log=.25, request_log=.6,
              queue=.1, progress=.25, delay=1.5)


def fingerprint(sample, floor):
    report = sample.extras['application']
    workload = sample.extras.get('workload_features')
    if not workload or report.get('state') != 'fresh':
        return None
    duration = (report['end_ns'] - report['start_ns']) / 1e9
    return dict(cores=workload['cores'], cpu_wait=workload['cpu_wait'],
                io_wait=workload['io_wait'], wake_log=math.log1p(workload['voluntary']),
                request_log=math.log1p(report['requests'] / duration),
                queue=report['wait_fraction'], progress=report['progress_per_s'] / floor,
                delay=report['p99_ms'])


def wake_share(point):
    # 将唤醒率与请求率之比映射到有限区间。
    # 接近 0.5 表示平均每个请求约有一次主动切换。
    delta = point['request_log'] - point['wake_log']
    if delta >= 0:
        ratio = math.exp(-delta)
        return ratio / (1 + ratio)
    return 1 / (1 + math.exp(delta))


# 按各维容差归一化距离，任一维越界时返回无穷大。
def distance(left, right):
    gaps = [abs(left[key] - right[key]) / limit for key, limit in LIMITS.items() if key != 'wake_log']
    gaps.append(abs(wake_share(left) - wake_share(right)) / LIMITS['wake_log'])
    return math.sqrt(sum(x*x for x in gaps) / len(gaps)) if max(gaps) <= 1 else math.inf


class TrialIndex:
    """从指定快照读取历史试探，供决策层评估风险。"""
    def __init__(self, path, environment):
        data = json.loads(Path(path).read_bytes())
        if not isinstance(data, dict) or data.get('schema') != 'oeagent-risk-v1':
            raise ValueError('invalid transfer snapshot')
        roots = data.get('runs')
        if not isinstance(roots, dict) or len(roots) > 128:
            raise ValueError('invalid transfer runs')
        for trials in roots.values():
            if not isinstance(trials, list) or not 1 <= len(trials) <= 64:
                raise ValueError('invalid transfer trials')
            for trial in trials:
                features = trial.get('features') if isinstance(trial, dict) else None
                if not isinstance(features, dict) or features.keys() != LIMITS.keys():
                    raise ValueError('invalid transfer features')
                delays = trial.get('after_ms')
                if not isinstance(delays, list) or len(delays) != 2:
                    raise ValueError('missing post-switch windows')
                values = [*features.values(), *delays]
                if not all(type(x) in (int, float) and 0 <= x < math.inf for x in values) or min(delays) <= 0:
                    raise ValueError('invalid transfer measurements')
        self.runs = roots if data.get('environment') == environment else {}

    # 每次运行只取最近的一条试探记录参与投票。
    def assess(self, sample, floor, target):
        point = fingerprint(sample, floor)
        if point is None:
            return None
        neighbors = []
        for run, trials in self.runs.items():
            # 每个负载计划只贡献一票。
            closest = min(trials, key=lambda t: distance(point, t['features']))
            gap = distance(point, closest['features'])
            if math.isfinite(gap):
                neighbors.append((gap, run, min(closest['after_ms'])))
        # 只取距离最近的来源，为当前负载判断延迟风险。
        nearest = sorted(neighbors)[:5]
        votes = sum(delay > target for _, _, delay in nearest)
        return dict(sources=[run for _, run, _ in nearest], late=votes,
                    veto=len(nearest) >= 3 and 5 * votes >= 4 * len(nearest))
