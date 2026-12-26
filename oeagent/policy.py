"""Assemble the same local policy for the run and goal commands."""
from .core import Gate
from .experience import ExperienceSkill, environment, read_history
from .feedback import (BacklogGuard, BacklogTool, FeedbackGate, FeedbackSkill,
                       FeedbackTool, TrialMemory)
from .learning import TrialHistory
from .transfer import TrialIndex
from .sampling import WakeSkill


class GoalFeedbackSkill(FeedbackSkill):
    """Keep a lost application feed from turning into an unrelated CPU-only trial."""
    def __init__(self, *args, window_count, learning=None):
        self.learning = learning
        super().__init__(*args)
        self.window_count = window_count
        self.phase = 'tracking'
        self.valid = 0
        self.interruptions = 0
        self.recoveries = 0
        self.return_to = None
        self.lost = False

    def confirmed(self, decision, now_ns):
        if self.learning:
            self.learning.confirmed(self, decision)
        super().confirmed(decision, now_ns)
        if self.learning and (decision.get('learning', {}).get('gain') is False
                              or (self.phase == 'interrupted' and decision['action'] == 'switch')):
            # A failed trial blocks only comparable retries in learning mode.
            self.blocked = False
        if self.lost:
            self.changed_ns = now_ns

    def decide(self, sample):
        desired, reason = self._decide(sample)
        if self.learning:
            return self.learning.advise(self, sample, desired, reason)
        return desired, reason

    # 区分反馈中断、恢复和正常跟踪，恢复后的数据不能与中断前的窗口拼成连续证据。
    def _decide(self, sample):
        report = sample.extras['application']
        state = report['state']
        self.lost = state not in ('fresh', 'duplicate')
        if self.lost:
            if self.phase == 'tracking':
                self.interruptions += 1
                self.return_to = self.previous or 'default'
            self.phase = 'interrupted'
            self.valid = self.healthy = self.improved = self.failures = 0
        if self.phase == 'tracking':
            return super().decide(sample)

        # Finish a pending rollback even if the producer comes back between votes.
        self.origin = 'recovery'
        self.trial = self.duplicate = False
        self.assessment = None
        if self.guard:
            self.guard.alarm = False
            self.guard.clear = 0
        if self.active != self.return_to:
            return self.return_to, 'rollback: application observations interrupted'
        if state == 'fresh' and report['start_ns'] >= self.changed_ns:
            self.phase = 'recovering'
            self.valid += 1
            if self.valid >= self.window_count:
                self.phase = 'tracking'
                self.recoveries += 1
                self.return_to = None
                return super().decide(sample)
        return self.active, 'await reliable application windows after interruption'


# run 与 goal 从同一入口组装策略和门控；仅在启用相应功能时引入历史、反馈或学习组件。
def build_policy(args, cfg, cpus, registry, skill):
    evidence = {}
    if args.experience or args.feedback_memory or args.transfer or args.learning:
        scope = environment(args.config, cpus)
    if args.experience:
        history = read_history(args.experience, scope)
        skill = ExperienceSkill(skill, history, len(cpus))
        evidence['experience'] = {k: len(v) for k, v in history.items()}
    if getattr(args, 'sampling', 'standard') == 'adaptive':
        skill = WakeSkill(skill)
    votes, cooldown = cfg['stable_samples'], cfg['cooldown_s']
    if not args.feedback:
        return skill, Gate(votes, cooldown), evidence

    registry.add(FeedbackTool(args.feedback, args.cgroup, max(1., 3 * args.interval)))
    memory = transfer = guard = None
    if args.feedback_memory:
        memory = TrialMemory(args.feedback_memory, scope, args.target_ms, args.min_progress)
        evidence['scoped_failure'] = memory.failure is not None
    if args.transfer:
        transfer = TrialIndex(args.transfer, scope)
        evidence['transfer_runs'] = len(transfer.runs)
    if args.backlog:
        registry.add(BacklogTool(args.backlog, args.cgroup, .15))
        guard = BacklogGuard()
    inputs = (skill, args.target_ms, args.min_progress, memory, transfer, guard)
    learning = None
    if args.learning:
        learning = TrialHistory(args.learning, scope, args.target_ms, args.min_progress)
        evidence['learning_scope'] = learning.scope
    if hasattr(args, 'window_count') or learning:
        skill = GoalFeedbackSkill(*inputs, window_count=getattr(args, 'window_count', 3), learning=learning)
    else:
        skill = FeedbackSkill(*inputs)
    return skill, FeedbackGate(skill, votes, cooldown), evidence
