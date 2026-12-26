"""Counterbalanced benchmark, fails closed; never substitutes dry-run for scx."""
import tempfile
import argparse, contextlib, csv, hashlib, json, os, random, selectors, signal, statistics, subprocess, sys, time
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT))
from oeagent.linux import CGROOT, doctor, parse_cpus, SCX
from oeagent.scx import load_config
from oeagent import experience
from workload import run_load

@contextlib.contextmanager
def running(cmd,log):
    with log.open('x') as f, log.with_suffix('.stderr').open('x') as err:
        # Direct file output avoids a full stdout pipe stalling long benchmark arms.
        p=subprocess.Popen(cmd,cwd=ROOT,stdout=f,stderr=err,text=True)
        try:
            end=time.monotonic()+12
            while True:
                if p.poll() is not None: raise RuntimeError('agent startup failed; inspect '+str(log.with_suffix('.stderr')))
                with log.open() as reader: first=reader.readline()
                if first.endswith('\n') and json.loads(first).get('event')=='ready': break
                if time.monotonic()>end: raise RuntimeError('agent readiness timeout')
                time.sleep(.025)
            yield p
            if p.poll() is not None: raise RuntimeError('agent stopped during experiment')
        finally:
            if p.poll() is None: p.terminate()
            try: p.wait(timeout=12)
            except subprocess.TimeoutExpired: p.kill(); p.wait(); raise RuntimeError('agent shutdown timeout')
            if p.returncode not in (130,0): raise RuntimeError('agent failed; inspect '+str(log.with_suffix('.stderr')))

@contextlib.contextmanager
def workload_group(enabled):
    if not enabled:
        yield None
        return
    group = Path(tempfile.mkdtemp(prefix='oeagent-bench-', dir=CGROOT))
    try:
        yield group
    finally:
        for attempt in range(20):
            try:
                group.rmdir()
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(.05)


# 将同一批次的测量作为配对证据处理；切勿把不同运行条件下的单项最好值拼成一次结果。
def update_history(history, rows):
    # The scenario groups matched runs only. Context comes from controller telemetry.
    groups = defaultdict(list)
    for row in rows:
        if row['arm'] in ('default', 'throughput', 'latency'):
            groups[row['repeat'], row['scenario']].append(row)
    accepted = 0
    for matched in groups.values():
        kinds = {row['context'] for row in matched}
        if len(kinds) != 1 or None in kinds:
            continue
        kind = kinds.pop()
        pair = {row['arm']: dict(blocks_per_s=row['blocks_per_s'], p99_ms=row['p99_ms'])
                for row in matched}
        if any(bool(row['timer_samples']) != (kind == experience.MIXED) for row in matched):
            continue
        experience.validate(kind, pair)
        history[kind] = (history.get(kind, []) + [pair])[-experience.HISTORY:]
        accepted += 1
    return accepted


def main():
    ar = argparse.ArgumentParser()
    ar.add_argument('--learn', action='store_true', help='save paired partial scheduling measurements')
    ar.add_argument('--experience', type=Path, help='compare a prior snapshot and save updated experience')
    ar.add_argument('--functional-only', action='store_true',
                    help='record real scheduler checks without a performance claim')
    ar.add_argument('--backend',choices=['scx','smoke'],required=True);ar.add_argument('--out',type=Path,required=True); ar.add_argument('--cpus'); ar.add_argument('--seconds',type=float,default=8);ar.add_argument('--repeat',type=int,default=5);ar.add_argument('--workers',type=int,default=3);ar.add_argument('--seed',type=int,default=42);ar.add_argument('--config',type=Path,default=ROOT/'configs/agent.json');a=ar.parse_args()
    if not (1<=a.repeat<=50 and .2<=a.seconds<=120 and 1<=a.workers<=32): ar.error('repeat 1..50, seconds .2..120, workers 1..32')
    cfg=a.config.resolve(strict=True); cpus=sorted(parse_cpus(a.cpus)) if a.cpus else sorted(os.sched_getaffinity(0))[:2]; cpustr=','.join(map(str,cpus))
    info=doctor(); actual=a.backend=='scx'
    performance = actual and not a.functional_only
    config = load_config(cfg)
    profile_config = config['profiles']
    scopes = {profile_config[name].get('scope', 'all') for name in ('throughput', 'latency')}
    if actual and len(scopes) != 1:
        ar.error('benchmark profiles must use the same scheduling scope')
    partial = actual and scopes == {'partial'}
    learning = a.learn or a.experience is not None
    if learning:
        if not performance or cfg != ROOT / 'configs/partial.json':
            ar.error('learning requires measured scx with configs/partial.json')
        env = experience.environment(cfg, cpus)
        history = experience.read_history(a.experience, env) if a.experience else {}
    if actual and info['sched_ext_state']!='disabled': ar.error('need a sched_ext-enabled kernel with no active scheduler; will not fall back to smoke')
    if a.out.exists(): ar.error('output directory must be new (no overwrite)')
    a.out.mkdir(parents=True); opts={k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()}; rng=random.Random(a.seed)
    (a.out/'environment.json').write_text(json.dumps(dict(environment=info,config=json.loads(cfg.read_text()),config_sha256=hashlib.sha256(cfg.read_bytes()).hexdigest(),args=opts,cpus=cpus,performance_evidence=performance),indent=2)); rows=[]
    arms=['default','throughput','latency','adaptive'] if actual else ['dry-run']; scenarios=['compute','mixed']
    if a.experience:
        # Freeze the inputs across repeats. No measurement from this run enters its decisions.
        experience.save_history(a.out / 'input.json', env, history)
        arms.append('learned')
    interval = config.get('benchmark_interval_s', .25)
    with (a.out/'raw.csv').open('x',newline='') as f:
        fields = ['backend', 'repeat', 'scenario', 'arm', 'blocks_per_s', 'p99_ms',
                  'timer_samples', 'switches', 'observed_profiles']
        if partial:
            fields.append('worker_ops')
        if learning:
            fields.extend(['context', 'experience_samples'])
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for rep in range(a.repeat):
            pairs=[(s,b) for s in scenarios for b in arms]; rng.shuffle(pairs)
            for scenario,arm in pairs:
                cmd=[sys.executable,'-m','oeagent','run','--offline','--config',str(cfg),'--backend','scx' if actual else 'dry-run','--samples','0','--interval',str(interval),'--cpus',cpustr,'--pin-agent'];
                if arm == 'learned':
                    cmd += ['--experience', str((a.out / 'input.json').resolve())]
                elif arm not in ('adaptive', 'dry-run'):
                    cmd += ['--fixed', arm]
                log=a.out/f'{rep}-{scenario}-{arm}.jsonl'
                with workload_group(partial) as group:
                    if group:
                        cmd += ['--cgroup', str(group)]
                    with running(cmd, log):
                        result = run_load(cpus, a.seconds, a.workers, scenario,
                                          group, partial and arm != 'default')
                if actual and (SCX/'state').read_text().strip()!='disabled': raise RuntimeError('default scheduler was not restored')
                events=[json.loads(l) for l in log.read_text().splitlines()]; samples=[r for r in events if r['event']=='sample']; profiles=set(r['active'] for r in samples)
                if actual and not samples: raise RuntimeError('no observed scheduler samples; increase duration')
                if partial and arm == 'default' and profiles != {'default'}:
                    raise RuntimeError('invalid baseline')
                if learning:
                    result['context'] = experience.stable_context(samples, len(cpus))
                    result['experience_samples'] = sum(r['decision_source'] == 'experience' for r in samples)
                if partial and arm != 'default':
                    observed = set(result['worker_ops'].split(',')) - {''}
                    logged = {r['kernel_ops'] for r in samples if r.get('kernel_ops')}
                    kept_default = arm == 'learned' and profiles == {'default'} and not logged and not observed
                    if not kept_default and (not observed or not observed.issubset(logged)):
                        raise RuntimeError(f'{arm}: no matching kernel and worker evidence, inspect {log}')
                    if arm not in ('adaptive', 'learned') and observed != {profile_config[arm]['ops']}:
                        raise RuntimeError(f'{arm}: unexpected scheduler {observed}')
                row=dict(backend=a.backend,repeat=rep,scenario=scenario,arm=arm,**result,switches=sum(r['action']=='switch' for r in samples),observed_profiles=','.join(sorted(profiles)));writer.writerow(row);f.flush();rows.append(row)
    summary={}
    for s in scenarios:
        summary[s]={}
        for arm in arms:
            group=[r for r in rows if r['arm']==arm and r['scenario']==s]; metrics={}
            for k in ('blocks_per_s','p99_ms'):
                vals=[r[k] for r in group if r[k] is not None];
                if vals: metrics[k]={'median':statistics.median(vals),'min':min(vals),'max':max(vals)}
            summary[s][arm]=metrics
        if performance:
            for arm in ('adaptive', 'learned'):
                if arm not in arms:
                    continue
                summary[s][arm + '_vs_default_percent'] = {
                    key: 100 * (summary[s][arm][key]['median'] / metric['median'] - 1)
                    * (1 if key == 'blocks_per_s' else -1)
                    for key, metric in summary[s]['default'].items() if metric['median'] > 0
                }
    note = 'positive gain = better' if performance else 'functional check only'
    result = dict(performance_evidence=performance, note=note, results=summary)
    if learning:
        result['accepted_pairs'] = update_history(history, rows)
        result['next_choices'] = {kind: experience.choose(kind, pairs) for kind, pairs in history.items()}
        if env != experience.environment(cfg, cpus):
            raise RuntimeError('configuration or binaries changed during calibration')
        experience.save_history(a.out / 'experience.json', env, history)
    (a.out / 'summary.json').write_text(json.dumps(result, indent=2))
    print('finished:', a.out)
if __name__=='__main__': main()
