"""Stable v1 tool/skill contracts and pure decision logic."""
from dataclasses import dataclass, field
import math
from typing import Protocol

PROFILES = ('default', 'throughput', 'latency')

@dataclass(frozen=True)
class Sample:
    """Capture CPU load, pressure and agent wake-up delay for one window."""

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
    """Collect one observation over an interval measured in seconds."""

    def sample(self, interval: float) -> Sample: ...
class Tool(Protocol):
    """Publish readings under a unique name and release owned resources on close."""

    name: str
    api_version: int
    def read(self) -> dict: ...
    def close(self) -> None: ...
class Actuator(Protocol):
    """Apply scheduling profiles and expose the currently active profile."""

    @property
    def current(self) -> str: ...
    def apply(self, profile: str) -> None: ...
    def close(self) -> None: ...
class Skill(Protocol):
    """Return the desired profile and its reason for a sample."""

    def decide(self, sample: Sample): ...

class Registry:
    """One namespace per tool; duplicate or incompatible tools are rejected."""
    def __init__(self): self.tools = {}
    def add(self, tool: Tool):
        """Register a version 1 tool under its unique name.

        Raises:
            ValueError: The version is unsupported or the name is empty or taken.
        """
        if tool.api_version != 1 or not tool.name or tool.name in self.tools:
            raise ValueError('invalid/duplicate tool: ' + str(tool.name))
        self.tools[tool.name] = tool
    def read(self): return {name: t.read() for name, t in self.tools.items()}
    def close(self):
        """Close all tools in reverse registration order and clear the registry.

        Raises:
            RuntimeError: A tool failed to close. All tools have been visited
                and the registry is empty when the error is raised.
        """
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
    """Changes require consecutive votes and cooldown (monotonic seconds)."""
    def __init__(self, votes=3, cooldown=5):
        if type(votes) is not int or votes < 1 or not math.isfinite(cooldown) or cooldown < 0: raise ValueError('invalid gate')
        self.votes, self.cooldown = votes, cooldown
        self.last, self.candidate, self.count = -math.inf, None, 0
    def update(self, desired, active, now):
        """Record a vote and return hold, debounce, cooldown or switch.

        Pass monotonic seconds from the same clock used by committed().
        """
        if desired == active:
            self.candidate, self.count = None, 0
            return 'hold'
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
        active = self.actuator.current  # health check even when there is no policy change
        desired, reason = self.skill.decide(s) if fixed is None else (fixed, 'fixed experiment arm')
        if desired not in PROFILES: raise ValueError('unknown profile: ' + str(desired))
        action = self.gate.update(desired, active, now)
        if action == 'switch':
            self.actuator.apply(desired)
            # 执行器切换成功后才开始计冷却时间。
            self.gate.committed(now)
        return dict(before=active, desired=desired, active=self.actuator.current, action=action, reason=reason)
