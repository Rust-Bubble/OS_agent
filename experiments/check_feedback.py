"""Recompute Redis deadlines and verify scheduler transitions from saved traces."""
import argparse
import csv
import gzip
import json
import math
from pathlib import Path
from statistics import median


# 输入为非空的纳秒延迟序列；按最近秩取第 99 百分位，返回毫秒，与窗口报告单位一致。
def p99(values):
    return sorted(values)[math.ceil(.99 * len(values)) - 1] / 1e6


def load_events(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def check_run(path):
    info = json.loads((path / 'environment.json').read_bytes())
    args = info['args']
    rate = args['rate']
    seconds = args['seconds']
    phase = args['phase_seconds']
    targets = args['targets']
    resident = args.get('resident', False)
    done = json.loads((path / 'complete.json').read_bytes())
    windows = load_events(path / 'windows.jsonl')
    events = load_events(path / 'actions.jsonl')
    if not done['restored'] or len(windows) != seconds or len(events) != seconds - 1:
        raise ValueError('incomplete run or scheduler cleanup failed')
    delays = []
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        for index, row in enumerate(csv.DictReader(trace)):
            plan, sent, reply = (int(row[key]) for key in ('planned_ns', 'sent_ns', 'reply_ns'))
            if plan != index * 10**9 // rate or not plan <= sent <= reply:
                raise ValueError(f'invalid timestamps at request {index}')
            delays.append(reply - plan)
    if len(delays) != seconds * rate or len(delays) != done['requests'] or p99(delays) != done['p99_ms']:
        raise ValueError('request count or overall P99 mismatch')

    missed = [0] * len(targets)
    late = [0] * len(targets)
    # Use the planned arrival clock, including any time waiting for telemetry.
    first_100ms = [0] * len(targets)
    switches = []
    sample_to_verified = []
    active = info['initial']
    sequence = done.get('initial_seq')
    pid = done.get('initial_pid')
    for second, window in enumerate(windows):
        group = second // phase
        target = targets[group]
        samples = delays[second * rate:(second + 1) * rate]
        if window['second'] != second or window['requests'] != rate or window['p99_ms'] != p99(samples):
            raise ValueError(f'window mismatch at second {second}')
        missed[group] += window['p99_ms'] > target
        late[group] += sum(delay / 1e6 > target for delay in samples)
        if second % phase == 0:
            count = (rate + 9) // 10
            first_100ms[group] = sum(delay / 1e6 > target for delay in samples[:count])
        if second == seconds - 1:
            break
        event = events[second]
        data = event['measurement']
        decision = event['decision']
        if (data['second'] != second or data['target_ms'] != target or data['p99_ms'] != window['p99_ms']
                or data['active'] != active or decision['before'] != active):
            raise ValueError(f'inconsistent telemetry at second {second}')
        changed = decision['active'] != active
        active = decision['active']
        if (changed != (decision['action'] == 'switch') or event['threads'] < args['workers'] + 1
                or event['ops'] != info['config']['profiles'][active]['ops']):
            raise ValueError(f'inconsistent scheduler at second {second}')
        if resident:
            expected = {'throughput': 'head', 'latency': 'preempt'}[active]
            if event['ops'] != 'oe_resident' or event['wake_mode'] != expected:
                raise ValueError(f'invalid map readback at second {second}')
        if changed:
            elapsed = (event['verified_ns'] - event['decision_ns']) / 1e6
            if elapsed != event['control_ms'] or elapsed <= 0:
                raise ValueError('invalid transition time')
            switches.append(elapsed)
            sample_to_verified.append((event['verified_ns'] - data['sampled_ns']) / 1e6)
            if not resident and sequence is not None:
                sequence += 1
        if event['enable_seq'] != sequence and sequence is not None:
            raise ValueError(f'unexpected scheduler attachment at second {second}')
        if pid is not None:
            if (pid != event['loader_pid']) != (changed and not resident):
                raise ValueError(f'unexpected loader change at second {second}')
            pid = event['loader_pid']
    if (done['worker_ops'] != info['config']['profiles'][active]['ops']
            or done.get('final_seq') != sequence or done.get('final_pid') != pid
            or done.get('final_profile', active) != active):
        raise ValueError('final scheduler mismatch')
    elapsed = sum(w['elapsed_s'] for w in windows)
    blocks = sum(w['blocks_per_s'] * w['elapsed_s'] for w in windows)
    if not math.isclose(blocks / elapsed, done['blocks_per_s']):
        raise ValueError('batch throughput mismatch')
    phase_size = rate * phase
    phase_p99 = [p99(delays[i:i + phase_size]) for i in range(0, len(delays), phase_size)]
    return dict(run=path.name, rate=rate, mode='resident' if resident else 'reload',
                targets=targets, phase_seconds=phase, requests=len(delays), phase_p99_ms=phase_p99,
                missed_windows=missed, late_requests=late, switch_ms=switches,
                first_100ms_late=first_100ms, sample_to_verified_ms=sample_to_verified,
                blocks_per_s=done['blocks_per_s'], enable_seq=sequence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    args = parser.parse_args()
    groups = {}
    for path in args.runs:
        try:
            result = check_run(path)
        except (ValueError, KeyError, OSError) as error:
            parser.error(f'{path}: {error}')
        print(json.dumps(result))
        key = result['rate'], result['mode'], tuple(result['targets']), result['phase_seconds']
        groups.setdefault(key, []).append(result)
    for (rate, mode, targets, seconds), runs in sorted(groups.items()):
        times = [ms for run in runs for ms in run['switch_ms']]
        sampled = [ms for run in runs for ms in run['sample_to_verified_ms']]
        print(json.dumps(dict(rate=rate, mode=mode, targets=targets, phase_seconds=seconds,
                              runs=len(runs), requests=sum(r['requests'] for r in runs),
                              switches=len(times), median_switch_ms=median(times) if times else None,
                              median_sample_to_verified_ms=median(sampled) if sampled else None,
                              first_100ms_late=list(map(sum, zip(*(r['first_100ms_late'] for r in runs)))),
                              missed_windows=list(map(sum, zip(*(r['missed_windows'] for r in runs)))),
                              late_requests=list(map(sum, zip(*(r['late_requests'] for r in runs)))),
                              median_blocks_per_s=median(r['blocks_per_s'] for r in runs))))


if __name__ == '__main__':
    main()
