"""Choose partial schedulers from paired, measured outcomes on the same machine."""
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median

from .core import PROFILES
from .workloads import Features, plan

COMPUTE = '计算密集'
MIXED = '混合争用'
HISTORY = 9


# 经验不仅绑定主机和 CPU 集合，还绑定配置与实际加载的二进制文件，不能只按策略名称复用。
def environment(config, cpus):
    """Scope measurements to this host, CPU set, configuration and loaded binaries."""
    files = [Path(config)]
    root = Path(__file__).resolve().parents[1] / 'extensions'
    files.extend(root / name for name in ('oe-scx', 'oe_latency.bpf.o', 'oe_throughput.bpf.o'))
    return dict(kernel=os.uname().release, host=os.uname().nodename, cpus=sorted(cpus),
                hashes=[hashlib.sha256(path.read_bytes()).hexdigest() for path in files])


def context(features, cpu_count):
    # Only transfer between saturated groups in the measured wake-rate range.
    if not (.8 * cpu_count <= features.cores <= 1.1 * cpu_count
            and .5 <= features.cpu_wait <= 1 and 0 <= features.io_wait < .05):
        return None
    kind = plan(features).kind
    if kind == COMPUTE and 0 <= features.voluntary < 12:
        return kind
    if kind == MIXED and 60 <= features.voluntary <= 300:
        return kind
    return None


# 样本不足或主导负载占比不足时不标注场景，以免把过渡阶段写成可复用经验。
def stable_context(samples, cpu_count):
    counts = Counter(context(Features(**s['sample']['extras']['workload_features']), cpu_count)
                     for s in samples)
    if len(samples) < 10:
        return None
    kind, votes = counts.most_common(1)[0]
    return kind if votes >= .7 * len(samples) else None


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate(kind, pair):
    if kind not in (COMPUTE, MIXED) or not isinstance(pair, dict) or set(pair) != set(PROFILES):
        raise ValueError('incomplete experience pair')
    for metrics in pair.values():
        if not isinstance(metrics, dict) or not _positive(metrics.get('blocks_per_s')):
            raise ValueError('invalid throughput evidence')
        delay = metrics.get('p99_ms')
        if (kind == MIXED and not _positive(delay)) or (kind == COMPUTE and delay is not None):
            raise ValueError('invalid timer evidence')


def read_history(path, expected):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('pairs'), dict):
        raise ValueError('invalid experience file')
    for kind, pairs in data['pairs'].items():
        if kind not in (COMPUTE, MIXED) or not isinstance(pairs, list) or len(pairs) > HISTORY:
            raise ValueError('invalid experience history')
        for pair in pairs:
            validate(kind, pair)
    if data.get('environment') != expected:
        return {}
    return data['pairs']


def save_history(path, env, history):
    data = dict(version=1, environment=env, pairs=history)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    # The benchmark owns a fresh directory. Publish only a complete snapshot.
    pending = path.with_suffix('.tmp')
    with pending.open('x', encoding='utf-8') as stream:
        stream.write(payload + '\n')
    pending.replace(path)


def choose(kind, pairs):
    """Require repeatable paired improvement, including a throughput floor for timers."""
    if len(pairs) < 3:
        return None
    candidates = []
    latency_rejected = False
    for profile in ('throughput', 'latency'):
        gains = []
        wins = 0
        losses = 0
        for pair in pairs:
            baseline, tested = pair['default'], pair[profile]
            rate = tested['blocks_per_s'] / baseline['blocks_per_s']
            if kind == MIXED:
                gain = 1 - tested['p99_ms'] / baseline['p99_ms']
                wins += rate >= .97 and tested['p99_ms'] <= .9 * baseline['p99_ms']
                losses += rate < .97 or tested['p99_ms'] >= 1.1 * baseline['p99_ms']
            else:
                gain = rate - 1
                wins += rate >= 1.03
            gains.append(gain)
        if profile == 'latency' and 3 * losses >= 2 * len(pairs):
            latency_rejected = True
        if 3 * wins >= 2 * len(pairs):
            candidates.append((median(gains), wins, profile))
    # Ambiguous timer evidence should not suppress the live latency safeguard.
    if not candidates and kind == MIXED and not latency_rejected:
        return None
    if not candidates:
        return 'default', f'{kind} · {len(pairs)} 轮配对中没有策略稳定达到收益门槛'
    gain, wins, profile = max(candidates)
    objective = '定时唤醒 P99 降低' if kind == MIXED else '吞吐提高'
    return profile, f'{kind} · {wins}/{len(pairs)} 轮达标 · {objective}中位数 {gain:.1%}'


class ExperienceSkill:
    api_version = 1

    def __init__(self, fallback, history, cpu_count):
        self.fallback = fallback
        self.cpu_count = cpu_count
        self.choices = {kind: choose(kind, pairs) for kind, pairs in history.items()}
        self.uncertain = {kind for kind, pairs in history.items()
                          if len(pairs) >= 3 and self.choices[kind] is None}
        self.origin = 'rules'

    def decide(self, sample):
        features = sample.extras.get('workload_features')
        kind = context(Features(**features), self.cpu_count) if features else None
        choice = self.choices.get(kind)
        if kind in self.uncertain:
            self.origin = 'rules_uncertain'
            profile, reason = self.fallback.decide(sample)
            return profile, 'inconclusive timer evidence / ' + reason
        self.origin = 'experience' if choice else 'rules'
        return choice or self.fallback.decide(sample)
