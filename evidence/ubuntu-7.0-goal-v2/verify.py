"""Independently check the archived goal and chat runs, without a Linux host or API."""
from collections import Counter
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TRIAL = ROOT / 'trial'
RISK = ROOT.parent / 'ubuntu-7.0-cross-app-v1/redis.json'


def require(ok, context):
    if not ok:
        raise ValueError(f'inconsistent evidence: {context}')


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def check_inputs():
    log = (ROOT / 'run.log').read_text(encoding='utf-8').splitlines()
    info = read(TRIAL / 'complete.json')
    require(info == dict(kernel=log[0], restored=True) and log[-1] == 'DONE', 'completion')
    require(log[1] == '4' and 'Ubuntu 24.04' in log[2] and 'OK' in log, 'platform/tests')
    hashes = read(RISK)['environment']['hashes']
    manifest = (ROOT / 'inputs.sha256').read_text().splitlines()
    require(len(manifest) == 64 and any('Ran 132 tests' in s for s in log), 'input count')
    for line in manifest:
        digest, name = line.split()
        require(f'{name}: OK' in log, name)
        if name in ('extensions/oe-scx', 'extensions/oe_latency.bpf.o', 'extensions/oe_throughput.bpf.o'):
            require(digest in hashes, name)
        else:
            path = RISK if name == '../cross-app-v1/redis.json' else ROOT / 'source' / name
            require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, path)
    return log


def verify(case, expected, sequence, log):
    folder = TRIAL / case
    cmd = read(folder / 'command.json')
    plan, *samples, result = rows(folder / 'agent.jsonl')
    observe = case == 'observe'
    require(plan['event'] == 'plan' and plan['offline'] and plan['cpus'] == [0], case)
    require(plan['mode'] == ('observe' if observe else 'apply') and ('--apply' in cmd) != observe, case)
    require(plan['cgroup'] == cmd[cmd.index('--cgroup')+1] and '--offline' in cmd, case)
    require(plan['samples'] == len(samples) == (13 if case == 'resume' else 8) and plan['interval_s'] == .1, case)
    require(plan['target_ms'] == 10 and plan['min_progress'] == (1e9 if case in ('interrupt', 'resume', 'unmet') else 100), case)
    require(('FeedbackTool' in plan['selected']) == (case != 'system'), case)
    require(('Scx' in plan['selected']) != observe and plan['capabilities']['opted_in'] == int(not observe), case)
    require(result['event'] == 'result' and result['restored'] is (None if observe else True), case)
    require([json.loads(s.split(' ', 1)[1]) for s in log if s.startswith(case + ' ')] == [result], case)
    if observe:
        denied, = rows(folder / 'refused.jsonl')
        require(denied['mode'] == 'apply' and denied['capabilities']['blockers'] and denied['inode'] == plan['inode'], case)
    if case == 'full':
        require(plan['evidence']['transfer_runs'] == len(read(RISK)['runs']) == 5, case)
    reports = {r['end_ns']: r for r in rows(folder / 'reports.jsonl')}
    windows, states, sources = Counter(), Counter(), Counter()
    active = 'observed' if observe else 'default'
    previous = since = result['started_ns']
    last_end, switches, rollbacks = 0, [], []
    recent = []
    by_policy, misses = {}, Counter()
    transitions = []
    require(plan['window_count'] == 3, case)
    for i, row in enumerate(samples):
        at = row['verified_ns']
        require(row['event'] == 'sample' and row['index'] == i and previous < at and row['before'] == active, case)
        previous = at
        sources[row['decision_source']] += 1
        app = row['sample']['extras'].get('application', {'state': 'not_configured'})
        state = app['state']
        states[state] += 1
        measured = None
        if state == 'fresh':
            end = app['end_ns']
            require(max(last_end, since) <= app['start_ns'] < end <= at, case)
            require(dict(reports[end], state='fresh') == dict(app, cgroup_inode=plan['inode']), case)
            require(app['progress_per_s'] == app['requests'] * 1e9 / (end-app['start_ns']), case)
            last_end = end
            latency = app['p99_ms'] <= plan['target_ms']
            progress = app['progress_per_s'] >= plan['min_progress']
            status = 'met' if latency and progress else 'missed'
            windows[status] += 1
            measured = dict(status=status, latency_ok=latency, progress_ok=progress, policy=active,
                            end_ns=end, p99_ms=app['p99_ms'], progress_per_s=app['progress_per_s'])
            outcome = measured
            recent = (recent + [measured])[-3:]
            by_policy.setdefault(active, Counter())[status] += 1
            if not latency:
                misses['latency'] += 1
            if not progress:
                misses['progress'] += 1
        else:
            require((case == 'system' and state == 'not_configured') or (case in ('interrupt', 'resume') and state == 'missing'), case)
            outcome = dict(status='unknown', reason=state)
            recent.clear()
            since = at
        require(row['measured'] == measured, case)
        if row['action'] == 'switch':
            require(not observe and row['desired'] != active and i > 0 and samples[i-1]['desired'] == row['desired'], case)
            since, active = at, row['desired']
            switches.append(active)
            recent.clear()
            sequence += int(active == 'throughput')
            outcome = dict(status='unknown', reason='await_post_switch_window')
        require(row['active'] == active, case)
        met = sum(w['status'] == 'met' for w in recent)
        verdict = 'unknown' if len(recent) < 3 else 'met' if met == 3 else 'missed'
        assessment = dict(status=verdict, required=3, available=len(recent), met=met)
        if recent:
            assessment.update(policy=active, max_window_p99_ms=max(w['p99_ms'] for w in recent),
                              min_progress_per_s=min(w['progress_per_s'] for w in recent))
        if len(recent) < 3:
            assessment['reason'] = outcome.get('reason', 'insufficient_windows')
        require(assessment == row['assessment'], (case, i))
        if not transitions or transitions[-1]['stage'] != row['stage']:
            transitions.append(dict(index=i, stage=row['stage'], reason=row['reason']))
        if row['stage'] in ('interrupted', 'recovering'):
            require(row['decision_source'] == 'recovery' and 'system_diagnosis' in row, case)
        require(row['rollback'] == (row['action'] == 'switch' and active == 'default'), case)
        if row['rollback']:
            reason = 'application observations interrupted' if case in ('interrupt', 'resume') else 'latency or progress objective missed'
            require(row['reason'] == 'rollback: ' + reason and row['trial_blocked'], case)
            rollbacks.append(dict(at_ns=at, reason=row['reason'], restored=active))
        if observe:
            require(row['action'] == 'observe' and 'kernel_ops' not in row, case)
        else:
            require(row['enable_seq'] == sequence and row['threads'] == 1, case)
            require(row['enabled'] == int(active != 'default') and row['kernel_ops'] == ('' if active == 'default' else 'oe_throughput'), case)
    require(switches == expected and len(switches) == result['switches'] and rollbacks == result['rollbacks'], case)
    require(dict(states) == result['observations'] and dict(sources) == result['sources'], case)
    require(dict(windows) == result['windows'] and outcome == result['outcome'], case)
    require(not (folder / 'memory.json').exists(), case)
    require(result['assessment'] == assessment and by_policy == result['by_policy'] and misses == result['misses'], case)
    require(transitions == result['transitions'] and not result['stopped'], case)
    require(result['interruptions'] == int(case in ('interrupt', 'resume')), case)
    require(result['recoveries'] == int(case == 'resume'), case)
    if case == 'resume':
        require([(t['index'], t['stage']) for t in transitions[-3:]] ==
                [(2, 'interrupted'), (4, 'recovering'), (6, 'tracking')], case)
    print(case, verdict, dict(windows), switches)
    return sequence


def check_chat(name, provider, sequence):
    data = read(ROOT / name / 'complete.json')
    require(data['provider'] == provider and data['replaced_group_rejected'], name)
    require([r['action'] for r in data['runs']] == ['preview', 'apply', 'offline', 'stop'], name)
    for row in data['runs']:
        action = row['action']
        report = row['report']
        apply = action in ('apply', 'stop')
        require(row['before'] == sequence and row['after'] == sequence + int(apply), action)
        sequence = row['after']
        require(report['target_ms'] == 10 and report['min_progress'] == 1e9, action)
        require(report['restored'] is (True if apply else None) and report['stopped'] == (action == 'stop'), action)
        require(report['rollbacks'] == int(action == 'apply'), action)
        require(report['switches'] == {'apply': 2, 'stop': 1}.get(action, 0), action)
        require(report['assessment']['status'] == ('unknown' if action == 'stop' else 'missed'), action)
    print(name, provider, 'preview, apply, offline, stop verified')
    return sequence


if __name__ == '__main__':
    log = check_inputs()
    seq = int(log[3])
    for case, expected in [('observe', []), ('full', []), ('system', ['throughput']),
                           ('interrupt', ['throughput', 'default']), ('unmet', ['throughput', 'default']),
                           ('resume', ['throughput', 'default'])]:
        seq = verify(case, expected, seq, log)
    seq = check_chat('chat', 'fixture', seq)
    require(seq == int(log[-2]), 'enable_seq')
    seq = check_chat('online', 'deepseek-flash', seq)
    require(seq == int(log[3]) + 8, 'final enable_seq')
    print('6 goal runs, 53 samples, 2 chat sequences, 8 attachments verified')
