"""Run one bounded, offline goal against an existing cgroup v2 workload."""
from collections import Counter, deque
from copy import copy
from contextlib import ExitStack
from dataclasses import asdict
import math
import os
from pathlib import Path
import time

from .core import Engine, LoadSkill, Registry
from .linux import SCX, group_path, parse_cpus
from .sampling import add_sampling, make_sensor
from .policy import build_policy
from .learning import validate_learning

CONFIG = Path(__file__).resolve().parents[1] / 'configs/partial.json'


def add_goal_parser(sub):
    p = sub.add_parser('goal', help='按应用目标诊断工作组，默认只读，始终离线')
    p.add_argument('--offline', action='store_true', help='兼容 run，始终使用本地规则')
    p.add_argument('--apply', action='store_true', help='在专用实验机启用局部 sched_ext，退出时恢复')
    p.add_argument('--target-ms', type=float, required=True, help='应用 P99 上限，毫秒')
    p.add_argument('--min-progress', type=float, required=True, help='应用每秒进度下限')
    add_goal_inputs(p, required=True)


def add_goal_inputs(p, required=False):
    p.set_defaults(config=CONFIG)
    add_sampling(p)
    p.add_argument('--cgroup', type=Path, required=required, help='目标叶工作组')
    p.add_argument('--cpus', help='核对工作线程 CPU 亲和性并集，默认自动获取')
    p.add_argument('--window-count', type=int, default=3, help='连续判定需要的有效窗口数，默认 3')
    p.add_argument('--interval', type=float, default=.1)
    p.add_argument('--samples', type=int, default=30)
    p.add_argument('--reports-dir', type=Path, help='从应用目录选择 application.json 和可用的 backlog.json')
    p.add_argument('--feedback', type=Path, help='应用原子发布的 JSON')
    p.add_argument('--backlog', type=Path, help='独立积压短窗')
    p.add_argument('--experience', type=Path, help='同环境基准经验')
    p.add_argument('--learning', type=Path, help='本应用持续学习记录，仅执行模式可写')
    p.add_argument('--feedback-memory', type=Path, help='同应用失败记录，仅执行模式可写')
    p.add_argument('--transfer', type=Path, help='跨应用风险快照')


def select_reports(a):
    if not a.reports_dir:
        return
    if a.feedback or a.backlog:
        raise ValueError('--reports-dir 与显式报告路径不能同时使用')
    directory = a.reports_dir.resolve(strict=True)
    if not directory.is_dir():
        raise ValueError('--reports-dir 需要目录')
    # A late publisher must not silently turn application control into CPU-only control.
    a.feedback = directory / 'application.json'
    backlog = directory / 'backlog.json'
    if backlog.is_file():
        a.backlog = backlog


def validate(a):
    validate_learning(a)
    if not all(math.isfinite(x) and x > 0 for x in (a.target_ms, a.min_progress)):
        raise ValueError('延迟和进度目标须为正有限数')
    if not 1 <= a.window_count <= 1000:
        raise ValueError('连续判定窗口数须在 1–1000 之间')
    if not .01 <= a.interval <= 300 or a.samples < 1:
        raise ValueError('采样间隔须在 0.01–300 秒之间，采样次数至少为 1')
    if (a.backlog or a.transfer or a.feedback_memory) and not a.feedback:
        raise ValueError('积压、跨应用风险和失败记录需要 --feedback')
    paths = [p.resolve() for p in (a.feedback, a.backlog, a.transfer, a.feedback_memory, a.experience) if p]
    if len(set(paths)) != len(paths):
        raise ValueError('各指标和经验文件须使用独立路径')


# 路径名不是工作组身份：按 inode 复核叶子工作组，再读取线程及其实际 CPU 亲和性。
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


# 核对当前成员和内核的逐线程启用状态；成功加载调度器不等于所有目标线程都已受控。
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
    def __init__(self, target, floor, start_ns, window_count=3):
        self.target, self.floor = target, floor
        self.since = start_ns
        self.recent = deque(maxlen=window_count)
        self.by_policy = {}
        self.misses = Counter()
        self.counts = Counter()
        self.states = Counter()
        self.sources = Counter()
        self.rollbacks = []
        self.switches = 0
        self.last_decision = None
        self.latest = dict(status='unknown', reason='no_window')

    def record(self, sample, row):
        report = sample.extras.get('application', {'state': 'not_configured'})
        state = report['state']
        self.states[state] += 1
        self.sources[row['decision_source']] += 1
        self.last_decision = {k: row[k] for k in ('desired', 'active', 'action', 'reason', 'decision_source')}
        measured = None
        if state == 'fresh' and report['start_ns'] >= self.since:
            latency = report['p99_ms'] <= self.target
            progress = report['progress_per_s'] >= self.floor
            status = 'met' if latency and progress else 'missed'
            self.counts[status] += 1
            measured = dict(status=status, latency_ok=latency, progress_ok=progress,
                            policy=row['before'], end_ns=report['end_ns'],
                            p99_ms=report['p99_ms'], progress_per_s=report['progress_per_s'])
            self.by_policy.setdefault(row['before'], Counter())[status] += 1
            if not latency:
                self.misses['latency'] += 1
            if not progress:
                self.misses['progress'] += 1
            self.recent.append(measured)
            self.latest = measured
        elif state != 'duplicate':
            self.recent.clear()
            if state not in ('fresh', 'not_configured'):
                self.since = row['verified_ns']
            reason = 'spanning_change' if state == 'fresh' else state
            self.latest = dict(status='unknown', reason=reason)
        if row['action'] == 'switch':
            self.recent.clear()
            self.switches += 1
            self.since = row['verified_ns']
            self.latest = dict(status='unknown', reason='await_post_switch_window')
            if row['rollback']:
                self.rollbacks.append(dict(at_ns=self.since, reason=row['reason'], restored=row['active']))
        return measured

    # 以近期窗口给出结论；有效窗口不足时返回 unknown，不能把缺失数据当成达标。
    def assessment(self):
        required = self.recent.maxlen
        met = sum(w['status'] == 'met' for w in self.recent)
        status = 'unknown'
        if len(self.recent) == required:
            status = 'met' if met == required else 'missed'
        result = dict(status=status, required=required, available=len(self.recent), met=met)
        if self.recent:
            result.update(policy=self.recent[-1]['policy'],
                          max_window_p99_ms=max(w['p99_ms'] for w in self.recent),
                          min_progress_per_s=min(w['progress_per_s'] for w in self.recent))
        if status == 'unknown':
            result['reason'] = self.latest.get('reason', 'insufficient_windows')
        return result

    def summary(self):
        return dict(outcome=self.latest, assessment=self.assessment(), by_policy=self.by_policy,
                    last_decision=self.last_decision,
                    misses=dict(self.misses), windows=dict(self.counts), observations=dict(self.states),
                    sources=dict(self.sources), switches=self.switches, rollbacks=self.rollbacks)


def selection(a, evidence):
    choices = {'ProcSensor': '工作组 CPU 用量、压力和主动切换', 'LoadSkill': '根据系统负载选择策略'}
    if a.sampling != 'standard':
        choices['RollingSensor'] = '复用相邻工作组采样边界'
        del choices['ProcSensor']
    if a.sampling == 'adaptive':
        choices['WakeSkill'] = '识别争用中的低占用唤醒线程'
    if a.experience:
        choices['ExperienceSkill'] = '按工作负载检索同环境配对' if evidence['experience'] else '无同环境配对，使用实时规则'
    if a.feedback:
        choices['FeedbackTool'] = '校验工作组、时间与报告完整性'
        choices['FeedbackSkill'] = '按 P99 和进度判断是否试探或回滚，断报后重新收集有效窗口'
    if a.learning:
        choices['TrialHistory'] = '按相似负载和近期试探结果决定是否探索，执行后复验'
    if a.feedback_memory:
        choices['TrialMemory'] = '核对相同目标下的近期失败'
    if a.transfer:
        choices['TrialIndex'] = '试探前核对相似运行的延迟风险' if evidence['transfer_runs'] else '无同环境经验，保留实时决策'
    if a.backlog:
        choices['BacklogTool'] = '独立短窗用于积压保护与恢复'
    if a.apply:
        choices['Scx'] = '局部调度，核对内核策略与目标线程，退出恢复'
    return choices


def stage(a, skill, row):
    if not a.feedback:
        return 'system_only'
    if skill.phase != 'tracking':
        return skill.phase
    if skill.guard and skill.guard.draining:
        return 'draining'
    if skill.previous is not None:
        return 'verify_trial'
    if row.get('learning', {}).get('mode') in ('skip', 'local_skip', 'budget'):
        return 'skip_trial'
    if row['decision_source'] in ('transfer', 'application_memory'):
        return 'skip_trial'
    return 'tracking'


def run_goal(a, emit, *, expected_inode=None, stop=None):
    from .scx import Scx, load_config
    a = copy(a)
    select_reports(a)
    validate(a)
    cfg = load_config(a.config)
    a.cgroup = group_path(a.cgroup)
    inode = a.cgroup.stat().st_ino
    if expected_inode is not None and inode != expected_inode:
        raise RuntimeError('工作组已更换，请重新诊断')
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
             window_count=a.window_count, metrics='application' if a.feedback else 'system_only', offline=True)
        sensor = make_sensor(a, registry, cpus)
        if a.apply:
            if caps['blockers']:
                raise RuntimeError('，'.join(caps['blockers']))
            act = Scx(cfg['profiles'], scheduler_cpus=os.sched_getaffinity(0))
            stack.callback(act.close)
            verify_threads(a.cgroup, inode, cpus, act.current)
            if a.learning:
                skill.learning.refresh()
            engine = Engine(skill, gate, act)
        started = time.monotonic_ns()
        if a.feedback:
            # A report from before acquiring the lease cannot describe our initial policy.
            skill.changed_ns = started
        results = GoalResult(a.target_ms, a.min_progress, started, a.window_count)
        last_stage = None
        transitions = []
        stopped = False
        for index in range(a.samples):
            if stop and stop.is_set():
                stopped = True
                break
            sample = sensor.sample(a.interval)
            if stop and stop.is_set():
                stopped = True
                break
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
                row['rollback'] = row['action'] == 'switch' and (skill.previous is not None or skill.phase == 'interrupted')
                if skill.phase != 'tracking':
                    recommendation, reason = skill.fallback.decide(sample)
                    row['system_diagnosis'] = dict(profile=recommendation, reason=reason,
                                                   source=getattr(skill.fallback, 'origin', 'rules'))
                skill.confirmed(row, row['verified_ns'])
                row.update(trial_pending=skill.previous is not None, trial_blocked=skill.blocked)
                if skill.assessment is not None:
                    row['transfer'] = skill.assessment
            measured = results.record(sample, row)
            current = stage(a, skill, row)
            if current != last_stage:
                transitions.append(dict(index=index, stage=current, reason=row['reason']))
                last_stage = current
            emit(event='sample', index=index, sample=asdict(sample), measured=measured,
                 stage=current, assessment=results.assessment(), **row)
    restored = None
    if a.apply:
        act.assert_default()
        verify_threads(a.cgroup, inode, cpus, 'default')
        restored = True
    emit(event='result', started_ns=started, restored=restored, stopped=stopped, transitions=transitions,
         interruptions=getattr(skill, 'interruptions', 0), recoveries=getattr(skill, 'recoveries', 0),
         **results.summary())
    return 0
