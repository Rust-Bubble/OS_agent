"""Run one bounded, offline goal against an existing cgroup v2 workload."""
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
import math
import os
from pathlib import Path
import time

from .core import Engine, LoadSkill, Registry
from .linux import ProcSensor, SCX, group_path, parse_cpus
from .policy import build_policy

CONFIG = Path(__file__).resolve().parents[1] / 'configs/partial.json'


def add_goal_parser(sub):
    p = sub.add_parser('goal', help='按应用目标诊断工作组，默认只读，始终离线')
    p.set_defaults(config=CONFIG)
    p.add_argument('--offline', action='store_true', help='兼容 run，始终使用本地规则')
    p.add_argument('--apply', action='store_true', help='在专用实验机启用局部 sched_ext，退出时恢复')
    p.add_argument('--cgroup', type=Path, required=True)
    p.add_argument('--cpus', help='核对工作线程 CPU 亲和性并集，默认自动获取')
    p.add_argument('--target-ms', type=float, required=True, help='应用 P99 上限，毫秒')
    p.add_argument('--min-progress', type=float, required=True, help='应用每秒进度下限')
    p.add_argument('--interval', type=float, default=.1)
    p.add_argument('--samples', type=int, default=30)
    p.add_argument('--feedback', type=Path, help='应用原子发布的 JSON')
    p.add_argument('--backlog', type=Path, help='独立积压短窗')
    p.add_argument('--experience', type=Path, help='同环境基准经验')
    p.add_argument('--feedback-memory', type=Path, help='同应用失败记录，仅执行模式可写')
    p.add_argument('--transfer', type=Path, help='跨应用风险快照')


def validate(a):
    if not all(math.isfinite(x) and x > 0 for x in (a.target_ms, a.min_progress)):
        raise ValueError('延迟和进度目标须为正有限数')
    if not .01 <= a.interval <= 300 or a.samples < 1:
        raise ValueError('采样间隔须在 0.01–300 秒之间，采样次数至少为 1')
    if (a.backlog or a.transfer or a.feedback_memory) and not a.feedback:
        raise ValueError('积压、跨应用风险和失败记录需要 --feedback')
    paths = [p.resolve() for p in (a.feedback, a.backlog, a.transfer, a.feedback_memory, a.experience) if p]
    if len(set(paths)) != len(paths):
        raise ValueError('各指标和经验文件须使用独立路径')


def members(group, inode):
    if group.stat().st_ino != inode or any(p.is_dir() for p in group.iterdir()):
        raise RuntimeError('目标必须是同一个叶工作组')
    tids = [int(x) for x in (group / 'cgroup.threads').read_text().split()]
    if not tids:
        raise RuntimeError('目标工作组已空')
    masks = set().union(*(os.sched_getaffinity(t) for t in tids))
    opted = [t for t in tids if os.sched_getscheduler(t) == getattr(os, 'SCHED_EXT', 7)]
    return tids, masks, opted


def capabilities(cfg, tids, opted):
    state = (SCX / 'state').read_text().strip() if (SCX / 'state').is_file() else 'unavailable'
    missing = []
    if state != 'disabled':
        missing.append('sched_ext 不可用或已占用')
    if len(opted) != len(tids):
        missing.append('目标线程尚未全部选择 SCHED_EXT')
    for profile in cfg['profiles'].values():
        loader = Path(profile['argv'][0])
        obj = loader.parent / (profile['ops'] + '.bpf.o')
        if profile.get('scope') != 'partial' or not os.access(loader, os.X_OK) or not obj.is_file():
            missing.append('缺少局部调度器或 BPF 对象 ' + profile['ops'])
    return dict(sched_ext=state, threads=len(tids), opted_in=len(opted), blockers=missing)


def verify_threads(group, inode, cpus, active):
    from .scx import task_enabled
    tids, masks, opted = members(group, inode)
    if masks != cpus or len(tids) != len(opted):
        raise RuntimeError('工作组 CPU 范围或调度类已变化')
    enabled = sum(task_enabled(t) for t in tids)
    if enabled != (len(tids) if active != 'default' else 0):
        raise RuntimeError('目标线程 ext.enabled 与内核策略不一致')
    return dict(threads=len(tids), enabled=enabled)


class GoalResult:
    """Attribute only complete windows to the policy active before the decision."""
    def __init__(self, target, floor, start_ns):
        self.target, self.floor = target, floor
        self.since = start_ns
        self.counts = Counter()
        self.states = Counter()
        self.sources = Counter()
        self.rollbacks = []
        self.switches = 0
        self.latest = dict(status='unknown', reason='no_window')

    def record(self, sample, row):
        report = sample.extras.get('application', {'state': 'not_configured'})
        state = report['state']
        self.states[state] += 1
        self.sources[row['decision_source']] += 1
        measured = None
        if state == 'fresh' and report['start_ns'] >= self.since:
            latency = report['p99_ms'] <= self.target
            progress = report['progress_per_s'] >= self.floor
            status = 'met' if latency and progress else 'missed'
            self.counts[status] += 1
            measured = dict(status=status, latency_ok=latency, progress_ok=progress,
                            policy=row['before'], end_ns=report['end_ns'],
                            p99_ms=report['p99_ms'], progress_per_s=report['progress_per_s'])
            self.latest = measured
        elif state != 'duplicate':
            reason = 'spanning_change' if state == 'fresh' else state
            self.latest = dict(status='unknown', reason=reason)
        if row['action'] == 'switch':
            self.switches += 1
            self.since = row['verified_ns']
            self.latest = dict(status='unknown', reason='await_post_switch_window')
            if row['rollback']:
                self.rollbacks.append(dict(at_ns=self.since, reason=row['reason'], restored=row['active']))
        return measured

    def summary(self):
        return dict(outcome=self.latest, windows=dict(self.counts), observations=dict(self.states),
                    sources=dict(self.sources), switches=self.switches, rollbacks=self.rollbacks)


def selection(a, evidence):
    choices = {'ProcSensor': '工作组 CPU 用量、压力和主动切换', 'LoadSkill': '系统指标诊断与反馈缺失时的后备规则'}
    if a.experience:
        choices['ExperienceSkill'] = '按工作负载检索同环境配对' if evidence['experience'] else '无同环境配对，使用实时规则'
    if a.feedback:
        choices['FeedbackTool'] = '校验工作组、时间与报告完整性'
        choices['FeedbackSkill'] = '按 P99 和进度判断是否试探或回滚'
    if a.feedback_memory:
        choices['TrialMemory'] = '核对相同目标下的近期失败'
    if a.transfer:
        choices['TrialIndex'] = '试探前核对相似运行的延迟风险'
    if a.backlog:
        choices['BacklogTool'] = '独立短窗用于积压保护与恢复'
    if a.apply:
        choices['Scx'] = '局部调度，核对内核策略与目标线程，退出恢复'
    return choices


def run_goal(a, emit):
    from .scx import Scx, load_config
    validate(a)
    cfg = load_config(a.config)
    a.cgroup = group_path(a.cgroup)
    inode = a.cgroup.stat().st_ino
    tids, cpus, opted = members(a.cgroup, inode)
    if a.cpus and parse_cpus(a.cpus) != cpus:
        raise ValueError('--cpus 与工作组线程的 CPU 亲和性并集不符')
    caps = capabilities(cfg, tids, opted)
    with ExitStack() as stack:
        registry = Registry()
        stack.callback(registry.close)
        skill, gate, evidence = build_policy(a, cfg, cpus, registry, LoadSkill(cfg['thresholds']))
        emit(event='plan', cgroup=str(a.cgroup), inode=inode, cpus=sorted(cpus),
             interval_s=a.interval, samples=a.samples, stable_samples=gate.votes, cooldown_s=gate.cooldown,
             target_ms=a.target_ms, min_progress=a.min_progress, mode='apply' if a.apply else 'observe',
             capabilities=caps, selected=selection(a, evidence), evidence=evidence,
             metrics='application' if a.feedback else 'system_only', offline=True)
        sensor = ProcSensor(registry, cpus, a.cgroup)
        if a.apply:
            if caps['blockers']:
                raise RuntimeError('，'.join(caps['blockers']))
            act = Scx(cfg['profiles'], scheduler_cpus=os.sched_getaffinity(0))
            stack.callback(act.close)
            verify_threads(a.cgroup, inode, cpus, act.current)
            engine = Engine(skill, gate, act)
        started = time.monotonic_ns()
        if a.feedback:
            # A report from before acquiring the lease cannot describe our initial policy.
            skill.changed_ns = started
        results = GoalResult(a.target_ms, a.min_progress, started)
        for index in range(a.samples):
            sample = sensor.sample(a.interval)
            if a.apply:
                verify_threads(a.cgroup, inode, cpus, act.current)
                row = engine.step(sample, (time.monotonic_ns() - started) / 1e9)
                row.update(kernel_ops=act.ops(), enable_seq=act.enable_seq(),
                           **verify_threads(a.cgroup, inode, cpus, row['active']))
            else:
                if members(a.cgroup, inode)[1] != cpus:
                    raise RuntimeError('工作组 CPU 范围已变化')
                desired, reason = skill.decide(sample)
                row = dict(before='observed', active='observed', desired=desired, action='observe', reason=reason)
            row.update(verified_ns=time.monotonic_ns(), decision_source=getattr(skill, 'origin', 'rules'), rollback=False)
            if a.feedback:
                row['rollback'] = row['action'] == 'switch' and skill.previous is not None
                skill.confirmed(row, row['verified_ns'])
                row.update(trial_pending=skill.previous is not None, trial_blocked=skill.blocked)
                if skill.assessment is not None:
                    row['transfer'] = skill.assessment
            measured = results.record(sample, row)
            emit(event='sample', index=index, sample=asdict(sample), measured=measured, **row)
    restored = None
    if a.apply:
        act.assert_default()
        verify_threads(a.cgroup, inode, cpus, 'default')
        restored = True
    emit(event='result', started_ns=started, restored=restored, **results.summary())
    return 0
