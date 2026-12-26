"""Verify recorded Redis requests, CPU work and per-role scheduling counters offline."""
import argparse
import gzip
import json
import math
import sys
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oeagent.core import Gate, Sample
from oeagent.service import DYNAMIC_ARMS, ROLLBACK_ARMS, InterferenceSkill
from oeagent.redis_choice import ChoiceSkill, context, select
from redis_schedule import plan


def p99(delays):
    return sorted(delays)[math.ceil(.99 * len(delays)) - 1] / 1e6


def check_actions(events, done, args, delays, dwell, selection=None):
    initial = done['initial']
    finish = done['finish']
    marks = finish['checkpoints']
    hz = args.get('sample_hz', 20)
    arm = args['arm']
    active = {'all': 'latency', 'target': 'latency', 'default': 'default'}.get(arm, 'throughput')
    if arm == 'choice':
        active = selection['initial']
    expected_ops = '' if active == 'default' else 'oe_service'
    if (initial['ops'] != expected_ops or bool(initial['loader']) != bool(expected_ops)
            or initial['mode'] != {'default': None, 'latency': 'preempt', 'throughput': 'head'}[active]
            or initial['active'] != active or len(events) != args['seconds'] * hz
            or len(marks) != len(events) + 1):
        raise ValueError('unexpected scheduler or sample count')
    skill = InterferenceSkill.for_arm(arm, args['target_ms'], args['batch_floor'],
                                      old_record='episodes' not in args)
    gate = Gate(2, .25)
    if arm == 'choice':
        skill = ChoiceSkill(selection, args['target_ms'], args['batch_floor'], hz)
        gate = Gate(1, 0)
    timed = arm == 'choice' or arm in (*ROLLBACK_ARMS, 'protect') or any('decision_ns' in e['decision'] for e in events)
    switches = []
    totals = dict(service_wakes=0, other_wakes=0, service_preempts=0, other_preempts=0)
    width = args['rate'] // hz
    for i, event in enumerate(events):
        sample = event['sample']
        status = event['status']
        decision = event['decision']
        if (sample['interval'] != i or status['sequence'] != initial['sequence']
                or status['threads'] < args['workers'] + 2 or decision['before'] != active):
            raise ValueError(f'inconsistent scheduler or thread evidence at {i}')
        if i + 1 < len(events):
            first, last = marks[i:i + 2]
            elapsed = last[0] - first[0]
            if (sample['p99_ms'] != p99(delays[i * width:(i + 1) * width])
                    or sample['sampled_ns'] != last[0] or elapsed <= 0
                    or not math.isclose(sample['blocks_per_s'], (last[1] - first[1]) * 1e9 / elapsed)
                    or not math.isclose(sample['wait_fraction'], (last[2] - first[2]) / elapsed)):
                raise ValueError(f'inconsistent telemetry at {i}')
            if dwell:
                indices = range(i * width, (i + 1) * width)
                if (sample['proxy_p99_ms'] != p99([dwell[j] for j in indices])
                        or sample['residual_p99_ms'] != p99([delays[j] - dwell[j] for j in indices])):
                    raise ValueError(f'inconsistent proxy measurements at {i}')
            elif 'proxy_p99_ms' in sample or 'residual_p99_ms' in sample:
                raise ValueError('unexpected proxy telemetry')
            if arm in (*DYNAMIC_ARMS, 'choice'):
                if (sample['active'] != active or sample['other_wakes_per_s'] != event['counters'].get('other_wakes', 0) * hz):
                    raise ValueError('invalid skill input')
                desired, reason = skill.decide(Sample(0, 0, 0, {'service': sample}))
                if (desired, reason) != (decision['desired'], decision['reason']):
                    raise ValueError(f'unexpected skill decision at {i}')
                if timed:
                    tick = decision.get('decision_ns')
                    previous = events[i - 1]['verified_ns'] if i else finish['base_ns']
                    if not isinstance(tick, int) or not max(previous, last[0]) <= tick <= event['verified_ns']:
                        raise ValueError(f'invalid decision timestamp at {i}')
                    action = gate.update(desired, active, tick / 1e9)
                    if (arm in ROLLBACK_ARMS and action == 'cooldown' and skill.tried_release
                            and active == 'throughput' and desired == 'latency'):
                        action = 'switch'
                    if action != decision['action']:
                        raise ValueError(f'unexpected gate action at {i}')
                    if action == 'switch':
                        gate.committed(tick / 1e9)
                skill.confirmed(decision)
        if arm == 'choice' and i + 1 == len(events) and decision['action'] != 'hold':
            raise ValueError('unexpected final transition')
        if (active != decision['active']) != (decision['action'] == 'switch'):
            raise ValueError('inconsistent profile switch')
        active = decision['active']
        if decision['action'] == 'switch':
            if (active != decision.get('desired') or (arm != 'choice' and
                    (arm not in DYNAMIC_ARMS or i == 0 or events[i - 1]['decision'].get('desired') != active))):
                raise ValueError('fixed arm changed')
            switches.append((active, (event['verified_ns'] - finish['base_ns']) / 1e6))
        mode = {'default': None, 'throughput': 'head', 'latency': 'preempt'}[active]
        expected_ops = '' if active == 'default' else 'oe_service'
        if (status['active'] != active or status['mode'] != mode or status['ops'] != expected_ops
                or status['loader'] != (initial['loader'] if expected_ops else None)):
            raise ValueError('map verification failed')
        counters = event['counters']
        if decision['before'] == 'default':
            if counters:
                raise ValueError('unexpected counters on default')
            continue
        for key in totals:
            if counters[key] < 0:
                raise ValueError('negative counter delta')
            totals[key] += counters[key]
        for role in ('service', 'other'):
            requests = counters[role + '_preempts']
            wakes = counters[role + '_wakes']
            if arm == 'choice' and role == 'service' and (i == 0 or events[i-1]['decision']['action'] != 'switch'):
                if requests != (wakes if decision['before'] == 'latency' else 0):
                    raise ValueError('inconsistent choice wake counters')
            if (requests > wakes or (arm == 'head' and requests)
                    or (arm != 'all' and role == 'other' and requests)
                    or ((arm == 'all' or (arm == 'target' and role == 'service')) and requests != wakes)):
                raise ValueError(f'unexpected {role} requests')
    if done['worker_ops'] != expected_ops:
        raise ValueError('wrong final worker scheduler')
    if initial['ops'] and (not totals['service_wakes'] or
                           (expected_ops and args.get('episodes', True) and not totals['other_wakes'])):
        raise ValueError('missing wake evidence')
    return switches, totals


def check_episodes(args, finish):
    expected = plan(args['phase_seconds'], args['period_us'], args['blocks'],
                    args.get('seed'), args.get('proxy_us'))
    actual = finish.get('episodes', [finish])
    if args.get('episodes', expected) != expected or len(actual) != len(expected):
        raise ValueError('CPU plan mismatch')
    base = finish['base_ns']
    result = []
    previous = 0
    for record, spec in zip(actual, expected):
        first = record['start_ns'] - base
        last = record['end_ns'] - base
        due = spec['offset_us'] * 1000
        final_due = due + (spec['bursts'] - 1) * spec['period_us'] * 1000
        if (record['bursts'] != spec['bursts'] or not previous <= first < last <= args['seconds'] * 10**9
                or first < due or last < final_due):
            raise ValueError('incomplete or mistimed CPU work')
        result.append(dict(start_ms=first / 1e6, end_ms=last / 1e6,
                           blocks=spec['blocks'] * spec['bursts']))
        previous = last
    return result


def check_usage(done):
    if 'usage_start' not in done and 'usage_end' not in done:
        return {}
    start, end = done['usage_start'], done['usage_end']
    if not start['wall_ns'] <= done['finish']['base_ns'] < done['finish']['checkpoints'][-1][0] <= end['wall_ns']:
        raise ValueError('resource clocks do not span measurement')
    elapsed = end['wall_ns'] - start['wall_ns']
    controller = end['controller_ns'] - start['controller_ns']
    loader = end['loader_ns'] - start['loader_ns']
    if (controller <= 0 or loader < 0 or end['controller_peak_kib'] <= 0
            or bool(done['initial']['loader']) != (end['loader_peak_kib'] > 0)):
        raise ValueError('invalid control process usage')
    return dict(controller_cpu_pct=100 * controller / elapsed, loader_cpu_pct=100 * loader / elapsed,
                combined_cpu_pct=100 * (controller + loader) / elapsed,
                controller_peak_kib=end['controller_peak_kib'], loader_peak_kib=end['loader_peak_kib'])


def batch_trials(events, finish, delays, args):
    """Count requests planned between a verified trial release and recovery or burst end."""
    changes = [e for e in events if e['decision']['action'] == 'switch']
    results = []
    rate = args['rate']
    base = finish['base_ns']

    def first_request(stamp):
        # The load generator schedules request i at floor(i * 1e9 / rate).
        return ((stamp - base) * rate + 10**9 - 1) // 10**9

    for i, event in enumerate(changes):
        if event['decision']['reason'] != 'batch below floor with latency headroom':
            continue
        start = event['verified_ns']
        episode = next((ep for ep in finish.get('episodes', [finish])
                        if ep['start_ns'] <= start < ep['end_ns']), None)
        if episode is None:
            continue
        end = episode['end_ns']
        recovered = i + 1 < len(changes) and changes[i + 1]['verified_ns'] < end
        if recovered:
            end = changes[i + 1]['verified_ns']
        requests = delays[first_request(start):first_request(end)]
        results.append(dict(start_ms=(start - base) / 1e6, duration_ms=(end - start) / 1e6,
                            recovered=recovered, requests=len(requests),
                            late=sum(d > args['target_ms'] * 1e6 for d in requests)))
    return results


# 离线交叉检查请求记录、后台工作量和调度计数；校验归档不会再次运行 Redis 负载。
def check_run(path):
    info = json.loads((path / 'environment.json').read_bytes())
    args = info['args']
    selection = None
    if args['arm'] == 'choice':
        selection = select(info['calibration'], context(info), args['target_ms'], args['batch_floor'])
        if selection != info['selection']:
            raise ValueError('incorrect initial choice')
    done = json.loads((path / 'complete.json').read_bytes())
    finish = done['finish']
    rate = args['rate']
    phase = args['phase_seconds']
    target = args['target_ms']
    windows = list(map(json.loads, (path / 'windows.jsonl').read_bytes().splitlines()))
    events = list(map(json.loads, (path / 'actions.jsonl').read_bytes().splitlines()))
    if not done['restored'] or len(windows) != phase * 3 or args['seconds'] != phase * 3:
        raise ValueError('incomplete trial')
    episodes = check_episodes(args, finish)
    delays = []
    dwell = []
    proxy_us = args.get('proxy_us')
    header = 'planned_ns,sent_ns,reply_ns'
    if proxy_us is not None:
        header += ',arrived_ns,released_ns'
    previous_release = 0
    with gzip.open(path / 'windows.csv.gz', 'rt') as trace:
        if next(trace).strip() != header:
            raise ValueError('invalid trace header')
        for i, line in enumerate(trace):
            planned, sent, reply, *relay = map(int, line.split(','))
            if not planned <= sent <= reply or planned != i * 10**9 // rate:
                raise ValueError('invalid request timestamps')
            if proxy_us is not None:
                arrived, released = relay
                minimum = proxy_us * 1000 if phase * 10**9 <= arrived < 2 * phase * 10**9 else 0
                if (not planned <= arrived <= released <= reply or released < previous_release
                        or released - arrived < minimum):
                    raise ValueError('invalid proxy timing')
                previous_release = released
                dwell.append(released - arrived)
            elif relay:
                raise ValueError('unexpected relay timestamps')
            delays.append(reply - planned)
    if (len(delays) != rate * phase * 3 or done['requests'] != len(delays)
            or done['p99_ms'] != p99(delays)):
        raise ValueError('request count or P99 mismatch')
    switches, counters = check_actions(events, done, args, delays, dwell, selection)
    marks = finish['checkpoints'][::args.get('sample_hz', 20)]
    missed = [0, 0, 0]
    late = [0, 0, 0]
    low = 0
    for i, window in enumerate(windows):
        first, last = marks[i:i + 2]
        data = delays[i * rate:(i + 1) * rate]
        elapsed = (last[0] - first[0]) / 1e9
        if (window['second'] != i or window['requests'] != rate or p99(data) != window['p99_ms']
                or not math.isclose((last[1] - first[1]) / elapsed, window['blocks_per_s'])
                or window['redis_wait_ns'] != last[2] - first[2]):
            raise ValueError(f'inconsistent window {i}')
        missed[i // phase] += window['p99_ms'] > target
        late[i // phase] += sum(delay > target * 1e6 for delay in data)
        low += window['blocks_per_s'] < args['batch_floor']
    elapsed = (marks[-1][0] - marks[0][0]) / 1e9
    batch = (marks[-1][1] - marks[0][1]) / elapsed
    if not math.isclose(batch, done['blocks_per_s']):
        raise ValueError('batch progress mismatch')
    starts = [t for profile, t in switches if profile == 'latency']
    detected = []
    outside = 0
    for t in starts:
        if not any(e['start_ms'] <= t <= e['end_ms'] for e in episodes):
            outside += 1
    for episode in episodes:
        onset = episode['start_ms']
        first = next((t for t in starts if onset <= t <= episode['end_ms']), None)
        if first is not None:
            detected.append(first - onset)
    return dict(usage=check_usage(done), outside_starts=outside, activation_ms=detected,
                batch_trials=batch_trials(events, finish, delays, args),
                run=path.name, arm=args['arm'], requests=len(delays), p99_ms=done['p99_ms'],
                missed=missed, late=late, below_floor=low, blocks_per_s=batch, switches=switches,
                periodic_blocks=sum(ep['blocks'] for ep in episodes), counters=counters,
                episodes=episodes, proxy_p99_ms=p99(dwell) if dwell else None,
                residual_p99_ms=p99([t - d for t, d in zip(delays, dwell)]) if dwell else None,
                start_ms=episodes[0]['start_ms'] if episodes else None,
                end_ms=episodes[-1]['end_ms'] if episodes else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    args = parser.parse_args()
    groups = {}
    reference = None
    for path in sorted(args.runs):
        try:
            info = json.loads((path / 'environment.json').read_bytes())
            settings = {k: v for k, v in info['args'].items() if k not in ('arm', 'out')}
            signature = (settings, info['sha256'], info['redis'])
            if reference is not None and reference != signature:
                raise ValueError('mixed workloads or binaries')
            reference = signature
            row = check_run(path)
        except (OSError, ValueError, KeyError) as error:
            parser.error(f'{path}: {error}')
        groups.setdefault(row['arm'], []).append(row)
        print(json.dumps(row))
    for arm, rows in sorted(groups.items()):
        resources = {}
        if all(r['usage'] for r in rows):
            resources = {key: median(r['usage'][key] for r in rows) for key in rows[0]['usage']}
        trials = [trial for row in rows for trial in row['batch_trials']]
        print(json.dumps(dict(arm=arm, runs=len(rows), requests=sum(r['requests'] for r in rows),
                              batch_trials=len(trials), recovered_trials=sum(t['recovered'] for t in trials),
                              trial_requests=sum(t['requests'] for t in trials),
                              trial_late=sum(t['late'] for t in trials),
                              median_usage=resources, outside_starts=sum(r['outside_starts'] for r in rows),
                              median_p99_ms=median(r['p99_ms'] for r in rows),
                              median_blocks_per_s=median(r['blocks_per_s'] for r in rows),
                              missed=sum(sum(r['missed']) for r in rows),
                              late=sum(sum(r['late']) for r in rows),
                              below_floor=sum(r['below_floor'] for r in rows),
                              service_preempts=sum(r['counters']['service_preempts'] for r in rows),
                              other_preempts=sum(r['counters']['other_preempts'] for r in rows))))


if __name__ == '__main__':
    main()
