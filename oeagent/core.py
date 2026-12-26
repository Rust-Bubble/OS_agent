"""第一版工具和策略接口，以及调度决策逻辑。"""
from dataclasses import dataclass, field
import math
from typing import Protocol

PROFILES = ('default', 'throughput', 'latency')

@dataclass(frozen=True)
class Sample:
    """记录单个窗口的 CPU 负载、压力和采样进程的唤醒延迟。"""

    busy: float      # 观测范围内的 CPU 忙碌时间占比，范围为 0 到 1。
    pressure: float  # CPU PSI some 等待时间占窗口时长的比例，范围为 0 到 1。
    wake_ms: float   # 采样进程自身的唤醒延迟，单位为毫秒。
    extras: dict = field(default_factory=dict)
    def __post_init__(self):
        for k in ('busy', 'pressure', 'wake_ms'):
            v = getattr(self, k)
            if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise ValueError('invalid sample: ' + k)
        if self.busy > 1 or self.pressure > 1: raise ValueError('fractions must be <= 1')

class Sensor(Protocol):
    """按给定时长采集一个窗口，时长单位为秒。"""

    def sample(self, interval: float) -> Sample: ...
class Tool(Protocol):
    """按唯一名称提供读数，关闭时释放占用的资源。"""

    name: str
    api_version: int
    def read(self) -> dict: ...
    def close(self) -> None: ...
class Actuator(Protocol):
    """应用调度策略并提供当前生效的策略名。"""

    @property
    def current(self) -> str: ...
    def apply(self, profile: str) -> None: ...
    def close(self) -> None: ...
class Skill(Protocol):
    """根据样本返回目标策略和选择理由。"""

    def decide(self, sample: Sample): ...

class Registry:
    """按工具名管理读数，各工具使用独立的名称空间。"""
    def __init__(self): self.tools = {}
    def add(self, tool: Tool):
        """注册接口版本为 1 的工具；名称为空、重名或版本不符时抛出 ValueError。"""
        if tool.api_version != 1 or not tool.name or tool.name in self.tools:
            raise ValueError('invalid/duplicate tool: ' + str(tool.name))
        self.tools[tool.name] = tool
    def read(self): return {name: t.read() for name, t in self.tools.items()}
    def close(self):
        """按注册逆序关闭全部工具并清空注册表。清理错误汇总为 RuntimeError，抛出时注册表已清空。"""
        errors = []
        for t in reversed(list(self.tools.values())):
            try: t.close()
            except Exception as e: errors.append(str(e))
        self.tools.clear()
        if errors: raise RuntimeError('; '.join(errors))

class LoadSkill:
    api_version=1
    def __init__(self, cfg):
        self.busy = float(cfg['busy']); self.psi = float(cfg['pressure']); self.wake = float(cfg['wake_ms']); self.traffic = float(cfg.get('egress_bps', 0))
        if not (0 < self.busy <= 1 and 0 < self.psi <= 1 and self.wake > 0 and self.traffic >= 0): raise ValueError('invalid thresholds')
    def decide(self, s):
        if 'workload_features' in s.extras:
            from .workloads import Features,plan
            decision=plan(Features(**s.extras['workload_features']))
            if self.traffic > 0 and s.pressure >= self.psi and s.extras.get('egress',{}).get('bytes_per_sec',0)>=self.traffic:
                return 'latency','工作组 CPU 争用并伴随活跃出站流量'
            return decision.profile, decision.kind+' / '+decision.evidence
        traffic = s.extras.get('egress', {}).get('bytes_per_sec', 0)
        if s.pressure >= self.psi and (s.wake_ms >= self.wake or (self.traffic > 0 and traffic >= self.traffic)):
            return 'latency', 'cpu contention and late wakeup or active egress'
        if s.busy >= self.busy: return 'throughput', 'sustained CPU demand'
        return 'default', 'no qualifying contention or saturation'

class Gate:
    """连续投票达到门槛且冷却结束时允许切换，时间按单调时钟的秒数计算。"""
    def __init__(self, votes=3, cooldown=5):
        if type(votes) is not int or votes < 1 or not math.isfinite(cooldown) or cooldown < 0: raise ValueError('invalid gate')
        self.votes, self.cooldown = votes, cooldown
        self.last, self.candidate, self.count = -math.inf, None, 0
    def update(self, desired, active, now):
        """记录本次投票，返回保持、等待票数、冷却或切换状态。时间戳与 committed 使用同一时钟。"""
        if desired == active:
            self.candidate, self.count = None, 0
            return 'hold'
        # 候选策略变化，连续票数从本次重新起算。
        if desired != self.candidate: self.candidate, self.count = desired, 0
        self.count += 1
        if self.count < self.votes: return 'debounce'
        if now - self.last < self.cooldown: return 'cooldown'
        return 'switch'
    def committed(self, now): self.last, self.candidate, self.count = now, None, 0

class Engine:
    def __init__(self, skill: Skill, gate, actuator: Actuator):
        self.skill, self.gate, self.actuator = skill, gate, actuator
    def step(self, s, now, fixed=None):
        active = self.actuator.current  # 保持现状时也检查执行器状态。
        desired, reason = self.skill.decide(s) if fixed is None else (fixed, 'fixed experiment arm')
        if desired not in PROFILES: raise ValueError('unknown profile: ' + str(desired))
        action = self.gate.update(desired, active, now)
        if action == 'switch':
            self.actuator.apply(desired)
            # 执行器切换成功后才开始计冷却时间。
            self.gate.committed(now)
        return dict(before=active, desired=desired, active=self.actuator.current, action=action, reason=reason)
