"""Independently check the five archived CLI runs, without a Linux host or API."""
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
    require(len(manifest) == 19, 'input count')
    for line in manifest:
        digest, name = line.split()
        require(f'{name}: OK' in log, name)
        if name.startswith('extensions/'):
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
    require(plan['samples'] == len(samples) == 8 and plan['interval_s'] == .1, case)
    require(plan['target_ms'] == 10 and plan['min_progress'] == (1e9 if case in ('interrupt','unmet') else 100), case)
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
        else:
            require((case == 'system' and state == 'not_configured') or (case == 'interrupt' and state == 'missing'), case)
            outcome = dict(status='unknown', reason=state)
        require(row['measured'] == measured, case)
        if row['action'] == 'switch':
            require(not observe and row['desired'] != active and i > 0 and samples[i-1]['desired'] == row['desired'], case)
            since, active = at, row['desired']
            switches.append(active)
            sequence += int(active == 'throughput')
            outcome = dict(status='unknown', reason='await_post_switch_window')
        require(row['active'] == active, case)
        require(row['rollback'] == (row['action'] == 'switch' and active == 'default'), case)
        if row['rollback']:
            reason = 'application observations interrupted' if case == 'interrupt' else 'latency or progress objective missed'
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
    print(case, outcome['status'], dict(windows), switches)
    return sequence


if __name__ == '__main__':
    log = check_inputs()
    seq = int(log[3])
    for case, expected in [('observe', []), ('full', []), ('system', ['throughput']),
                           ('interrupt', ['throughput', 'default']), ('unmet', ['throughput', 'default'])]:
        seq = verify(case, expected, seq, log)
    require(seq == int(log[-2]), 'enable_seq')
    print('5 runs, 40 samples, 3 attachments, 2 rollbacks verified')
