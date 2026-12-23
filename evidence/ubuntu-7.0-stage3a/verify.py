"""Offline verification of the two CRC32 series. No model or Linux access required."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
HOUR = 3600 * 10**9


def check(condition, where):
    if not condition:
        raise ValueError(str(where))


def lines(path):
    return path.read_text(encoding='utf8').splitlines()


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def verify_score(event, report, sample, history, local):
    context = dict(profile='default', busy=sample['busy'], delay=report['p99_ms']/10,
                   wait=report['wait_fraction'], progress=report['progress_per_s'])
    check(context == event['context'], event)
    weights = []
    for old in history:
        age = event['at_ns'] - old['at_ns']
        if (0 <= age < 6*HOUR and abs(old['busy'] - context['busy']) <= .25
                and abs(old['wait'] - context['wait']) <= .15
                and abs(old['delay'] - context['delay']) <= .20
                and abs(old['progress'] - context['progress']) <= old['progress'] * .2):
            check(not old['gain'], old)
            weights.append(2 ** (-age / HOUR))
    score = sum(weights) / (1 + sum(weights))
    check((len(weights), 0, round(score, 6)) == (event['matches'], event['gains'], event['confidence']), event)
    if event['mode'] == 'local_skip':
        check(local and weights, event)
    else:
        check(event['mode'] == ('skip' if score >= .6 else 'explore'), event)


def verify_trial(folder, trial, records, scope):
    rows = [json.loads(line) for line in lines(folder / 'agent.jsonl')]
    reports = {r['end_ns']: r for r in map(json.loads, lines(folder / 'reports.jsonl'))}
    seq = trial['start']
    observe = trial['case'] == 'observe'
    active = 'observed' if observe else 'default'
    pending = None
    local = False
    verified = last = changed = 0
    windows = []
    outcomes = []
    modes = Counter()
    check('--offline' in trial['cmd'] and len(rows) == 12, folder)
    if rows[0]['event'] == 'plan':
        check(rows[-1]['event'] == 'result' and rows[-1]['restored'] == (None if observe else True), folder)
        if trial['arm'] == 'learn':
            check(rows[0]['evidence']['learning_scope'] == scope, folder)
    else:
        check(rows[0]['event'] == 'ready' and rows[-1]['event'] == 'closed', folder)
    for row in rows[1:-1]:
        check(row['event'] == 'sample' and row['before'] == active and row['verified_ns'] > verified, folder)
        verified = row['verified_ns']
        sample = row['sample']
        report = sample['extras']['application']
        if report['state'] == 'fresh':
            raw = reports[report['end_ns']]
            check(last <= raw['start_ns'] < raw['end_ns'] <= verified, folder)
            last = raw['end_ns']
            check(all(raw[k] == v for k, v in report.items() if k != 'state'), folder)
            check(raw['progress_per_s'] == raw['requests'] * 1e9/(last-raw['start_ns']), folder)
            if raw['start_ns'] >= changed:
                windows.append(raw)
                if pending:
                    outcomes.append(raw['p99_ms'] <= 10 and raw['progress_per_s'] >= 1.03*pending['progress'])
        if row['action'] == 'switch':
            check(row['active'] == row['desired'] and active != row['active'], folder)
            active = row['active']
            changed = verified
            seq += int(active != 'default')
        check(active == row['active'], folder)
        if observe:
            check(row['action'] == 'observe', folder)
        else:
            check(row['kernel_ops'] == ('' if active == 'default' else 'oe_' + active), folder)
            check(row['enable_seq'] == seq, folder)
            if 'enabled' in row:
                check(row['threads'] == 1 and row['enabled'] == int(active != 'default'), folder)
        event = row.get('learning')
        if not event:
            continue
        check(trial['arm'] == 'learn', folder)
        mode = event['mode']
        modes[mode] += 1
        if 'matches' in event:
            verify_score(event, report, sample, records, local)
            if mode in ('skip', 'local_skip'):
                check(row['action'] == 'hold' and active == 'default', folder)
            if event.get('started'):
                check(active == 'throughput' and row['action'] == 'switch', folder)
                pending = event['context']
                outcomes = []
        elif mode == 'record':
            check(pending and outcomes[-2:] == [False, False] and not event['gain'], folder)
            check(active == 'default' and row['action'] == 'switch', folder)
            record = trial['history']['records'][len(records)]
            check(record == dict(pending, gain=False, scope=scope, at_ns=record['at_ns']), record)
            records.append(record)
            local = True
            pending = None
        elif mode == 'discard':
            check(pending and report['state'] == 'missing', folder)
            pending = None
    check(seq == trial['end'] and not pending, folder)
    if trial['arm'] == 'learn':
        check((trial['history'] or {'records': []})['records'] == records, folder)
        if trial['case'] == 'interrupt':
            check(modes['discard'] == 1 and rows[-1]['interruptions'] == 1 and active == 'default', folder)
    return windows, modes


def verify(folder):
    for manifest, base in [('records.sha256', folder), ('inputs.sha256', folder / 'source')]:
        for line in lines(folder / manifest):
            digest, name = line.split()
            check(hashlib.sha256((base / name).read_bytes()).hexdigest() == digest, name)
    results = folder / 'results'
    complete = read(results / 'complete.json')
    scope = read(results / 'learn.json')['records'][0]['scope']
    check(complete['restored'] and complete['kernel'] == '7.0.0-44-generic', complete)
    sequence = complete['initial']
    records = []
    switches = defaultdict(list)
    cpu = defaultdict(list)
    metrics = defaultdict(list)
    totals = Counter()
    cases = lines(folder / 'run.log')
    check(len(cases) == 32 and len({line.split()[0] for line in cases}) == 32, folder)
    for line in cases:
        name, size, loads, _ = line.split()
        trial = read(results / name / 'trial.json')
        check(trial['start'] == sequence and trial['end'] - sequence == int(loads), name)
        sequence = trial['end']
        windows, modes = verify_trial(results / name, trial, records, scope)
        totals.update(modes)
        if name in ('observe', 'interrupt'):
            check(trial['history'] is None and trial['case'] == name, name)
            continue
        arm = trial['arm']
        index = len(switches[arm])
        check(name == f'{index:02d}-{arm}' and int(size) == trial['block_mib'] == [1,1,1,4,4,4,1,4,1,4][index], name)
        switches[arm].append(int(loads))
        cpu[arm].append(trial['cpu_s'])
        metrics[arm, size].extend(windows)
    check(records == read(results / 'learn.json')['records'], folder)
    check(switches['learn'] == [1,1,0,1,1,0,0,0,0,0], switches)
    if folder.name == 'v3':
        chat = read(results / 'chat/trial.json')
        transcript = (results / 'chat/terminal.log').read_text(encoding='utf8')
        check(chat['start'] == sequence and chat['end'] == sequence + 1, chat)
        check('--offline' in chat['cmd'] and all(s in transcript for s in ('只读', '置信分', '已记录试探失败', '已恢复默认调度')), chat)
        check(read(results / 'chat/history.json')['records'][0]['gain'] is False, chat)
        sequence = chat['end']
    check(sequence == complete['final'], complete)
    print(folder.name, '32 runs, 320 samples', complete, totals)
    for arm in ('plain', 'memory', 'learn'):
        print(arm, 'loads', sum(switches[arm]), switches[arm], 'median CPU ms', round(1000*median(cpu[arm]), 2))
        for size in ('1', '4'):
            windows = metrics[arm, size]
            print(size, 'MiB, windows', len(windows), 'median window P99 ms / blocks/s',
                  round(median(w['p99_ms'] for w in windows), 4), round(median(w['progress_per_s'] for w in windows), 1))
    return sequence


if __name__ == '__main__':
    check(verify(ROOT / 'v2') == read(ROOT / 'v3/results/complete.json')['initial'], 'kernel sequence gap')
    verify(ROOT / 'v3')
