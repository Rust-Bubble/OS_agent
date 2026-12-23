"""Assemble the same local policy for the run and goal commands."""
from .core import Gate
from .experience import ExperienceSkill, environment, read_history
from .feedback import (BacklogGuard, BacklogTool, FeedbackGate, FeedbackSkill,
                       FeedbackTool, TrialMemory)
from .transfer import TrialIndex


def build_policy(args, cfg, cpus, registry, skill):
    evidence = {}
    if args.experience or args.feedback_memory or args.transfer:
        scope = environment(args.config, cpus)
    if args.experience:
        history = read_history(args.experience, scope)
        skill = ExperienceSkill(skill, history, len(cpus))
        evidence['experience'] = {k: len(v) for k, v in history.items()}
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
    skill = FeedbackSkill(skill, args.target_ms, args.min_progress, memory, transfer, guard)
    return skill, FeedbackGate(skill, votes, cooldown), evidence
