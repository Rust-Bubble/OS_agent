import argparse
from contextlib import ExitStack
from dataclasses import asdict
import json
import os
from pathlib import Path
import signal
import sys
import time
from .core import Engine, Gate, LoadSkill, Registry, Sample
from .linux import doctor, parse_cpus, ProcSensor
from .plugins import EgressTool, WeightTool
from .sampling import add_sampling, make_sensor
from .scx import DryRun, Scx, load_config, task_enabled

ROOT=Path(__file__).resolve().parents[1]

def emit(**d): print(json.dumps(d,ensure_ascii=False,allow_nan=False),flush=True)

def demo():
    # Five observations per stage span the default five-second cooldown on replay.
    for s in [Sample(.12,.01,.1),Sample(.92,.25,.2),Sample(.83,.30,5.),Sample(.08,.01,.1)]:
        for _ in range(5): yield s

# 从指定文件回放采样；与现场采集分开，便于在同一输入上复查策略判断。
def replay(path):
    with open(path,encoding='utf-8') as f:
        for line in f:
            if line.strip():
                row=json.loads(line)
                if 'event' in row and row['event']!='sample': continue
                yield Sample(**row.get('sample',row))

# 验收以实际策略切换顺序和卸载后的内核状态为准，不能只看子进程是否正常退出。
def live_trial(emit=emit):
    """Observe a changing job without passing its phase schedule to the agent."""
    from .govern import trial_group
    cfg = load_config(ROOT / 'configs/partial.json')
    transitions = []
    with ExitStack() as stack:
        registry = Registry()
        stack.callback(registry.close)
        actuator = Scx(cfg['profiles'])
        stack.callback(actuator.close)
        group, worker = stack.enter_context(trial_group('mixed', partial=True))
        sensor = ProcSensor(registry, cgroup=group)
        engine = Engine(LoadSkill(cfg['thresholds']),
                        Gate(cfg['stable_samples'], cfg['cooldown_s']), actuator)
        start = time.monotonic()
        emit(event='ready', backend='scx', source='live', pid=worker.pid,
             active=actuator.current, cgroup=str(group))
        while time.monotonic() - start < 7:
            sample = sensor.sample(.2)
            now = time.monotonic() - start
            row = engine.step(sample, now)
            enabled = task_enabled(worker.pid)
            if enabled != (row['active'] != 'default'):
                raise RuntimeError('worker scheduling class disagrees with kernel ops')
            if row['action'] == 'switch':
                transitions.append(row['active'])
            emit(event='sample', backend='scx', source='live', decision_source='rules',
                 t=round(now, 3), sample=asdict(sample), kernel_ops=actuator.ops(),
                 worker_enabled=enabled, enable_seq=actuator.enable_seq(), **row)
    restored = actuator.state() == 'disabled'
    passed = restored and transitions == ['throughput', 'latency', 'default']
    emit(event='closed', restored=restored, transitions=transitions, passed=passed)
    return 0 if passed else 2


def main(argv=None):
    ap=argparse.ArgumentParser(description='openEuler adaptive resource agent'); sub=ap.add_subparsers(dest='cmd',required=True)
    sub.add_parser('doctor'); sub.add_parser('demo'); check = sub.add_parser('api-check', help='test one synthetic sample against the configured model')
    check.add_argument('--goal', action='store_true', help='用合成目标验证 DeepSeek 解析，不执行调度')
    sub.add_parser('live-trial', help='验证专用工作进程的局部 sched_ext 自动切换及恢复')
    from .goal import add_goal_inputs, add_goal_parser
    add_goal_parser(sub)
    r=sub.add_parser('run'); r.add_argument('--backend',choices=['dry-run','scx'],default='dry-run'); r.add_argument('--config',default=str(ROOT/'configs/agent.json')); r.add_argument('--interval',type=float,default=.5); r.add_argument('--samples',type=int,default=20,help='0 = until interrupted'); r.add_argument('--replay'); r.add_argument('--cpus'); r.add_argument('--cgroup'); r.add_argument('--egress-helper'); r.add_argument('--apply-weight',action='store_true'); r.add_argument('--fixed',choices=['default','latency','throughput']); r.add_argument('--pin-agent',action='store_true',help='pin telemetry thread to --cpus for wake-delay observation');
    add_sampling(r)
    r.add_argument('--tool-plugin',action='append',default=[],help='trusted installed oeagent.tools entry point; repeatable')
    r.add_argument('--skill-plugin',help='trusted installed oeagent.skills entry point')
    r.add_argument('--feedback', type=Path, help='atomic application metrics JSON for this cgroup')
    r.add_argument('--backlog', type=Path, help='independent pending-request and CPU queue observations')
    r.add_argument('--transfer', type=Path, help='frozen cross-application risk snapshot for feedback trials')
    r.add_argument('--learning', type=Path, help='dedicated application trial history')
    r.add_argument('--feedback-memory', type=Path, help='dedicated failed-trial record for this application')
    r.add_argument('--target-ms', type=float, help='application P99 objective')
    r.add_argument('--min-progress', type=float, help='application progress floor per second')
    r.add_argument('--experience', type=Path, help='read a measured partial benchmark snapshot')
    r.add_argument('--offline', action='store_true', help='use local rules only; do not read a key or contact the model')
    chat=sub.add_parser('chat',help='中文交互终端：输入 / 查看命令')
    chat.add_argument('--offline',action='store_true',help='不读取密钥、不访问模型服务')
    add_goal_inputs(chat)
    a=ap.parse_args(argv)
    if a.cmd in ('goal', 'live-trial', 'run') and not getattr(a, 'replay', None):
        from .live_status import LiveStatus
        apply = (a.cmd == 'live-trial' or getattr(a, 'apply', False)
                 or getattr(a, 'backend', None) == 'scx' or getattr(a, 'apply_weight', False))
        with LiveStatus('apply' if apply else 'observe') as status:
            def report(**event):
                emit(**event)
                status.publish(event)
            return dispatch(ap, a, report)
    return dispatch(ap, a, emit)


def dispatch(ap, a, emit):
    if a.cmd == 'goal':
        from .goal import run_goal
        return run_goal(a, emit)
    if a.cmd == 'live-trial':
        return live_trial(emit)
    if a.cmd=='chat':
        from .chat import launch
        if not a.cgroup and any((a.sampling != 'standard', a.feedback, a.backlog, a.experience, a.feedback_memory, a.learning, a.transfer, a.reports_dir, a.cpus)):
            ap.error('请用 --cgroup 绑定目标工作组')
        if a.cgroup and not .01 <= a.interval <= 1:
            ap.error('交互采样间隔须在 0.01–1 秒之间')
        return launch(offline=a.offline, goal_options=a if a.cgroup else None)
    if a.cmd=='api-check':
        from . import model_api
        key=model_api.read_key()
        if not key: emit(event='api-check',ok=False,error='missing_key'); return 2
        try:
            if a.goal:
                from .dialogue import remote_intent
                question = '请诊断这个服务能否把 P99 控制在 3.5 毫秒以内，同时每秒至少处理 12000 个任务。'
                op, arg, _ = remote_intent(key, question, {'goal_bound': True}, [])
                if (op, arg) != ('goal', '3.5 12000'):
                    raise model_api.ApiError('goal_mismatch')
                emit(event='api-check', ok=True, decision_source='model', model=model_api.MODEL,
                     op=op, target_ms=3.5, min_progress=12000, applied=False)
                return 0
            profile=model_api.request_profile(key,Sample(.35,.03,1))
        except model_api.ApiError as e: emit(event='api-check',ok=False,error=str(e)); return 2
        emit(event='api-check',ok=True,decision_source='model',profile=profile); return 0
    if a.cmd=='doctor': emit(**doctor()); return 0
    if a.cmd=='demo':
        eng=Engine(LoadSkill(dict(busy=.7,pressure=.12,wake_ms=2)),Gate(3,3),DryRun())
        for i,s in enumerate(demo()): emit(event='sample',backend='dry-run',source='synthetic-demo',t=i,sample=asdict(s),**eng.step(s,i))
        return 0
    if not 0.01<=a.interval<=300 or a.samples<0: raise ValueError('interval range .01..300; samples >= 0')
    if a.replay and (a.backend!='dry-run' or a.egress_helper or a.apply_weight): raise ValueError('replay may never modify the OS or use live hooks')
    if (a.egress_helper or a.apply_weight) and not a.cgroup: raise ValueError('extensions require --cgroup')
    if a.apply_weight and a.backend!='scx': raise ValueError('dry-run cannot write cpu.weight')
    if a.sampling != 'standard' and (not a.cgroup or a.replay or a.fixed or a.skill_plugin):
        ap.error('rolling sampling requires a live cgroup and automatic built-in policy')
    if a.pin_agent and not a.cpus: raise ValueError('--pin-agent requires --cpus')
    cfg=load_config(a.config); cpus=parse_cpus(a.cpus) if a.cpus else None
    if a.learning:
        from .learning import validate_learning
        from .goal import verify_threads
        validate_learning(a)
    if a.feedback or a.experience:
        if (a.backend != 'scx' or not a.cgroup or not cpus or a.fixed or a.skill_plugin
                or a.apply_weight or Path(a.config).resolve() != ROOT / 'configs/partial.json'):
            raise ValueError('feedback and experience require live partial.json scx, --cgroup, --cpus and automatic policy')
    if a.feedback:
        if a.target_ms is None or a.min_progress is None:
            ap.error('--feedback requires --target-ms and --min-progress')
        if a.feedback_memory and a.feedback.resolve() == a.feedback_memory.resolve():
            ap.error('feedback and memory files must differ')
        if a.transfer and a.transfer.resolve() in {path.resolve() for path in (a.feedback, a.feedback_memory) if path}:
            ap.error('transfer snapshot must be separate from feedback and memory')
        if a.backlog and a.backlog.resolve() in {p.resolve() for p in (a.feedback, a.feedback_memory, a.transfer, a.experience) if p}:
            ap.error('backlog observations need a separate path')
    elif a.backlog or a.transfer or a.target_ms is not None or a.min_progress is not None or a.feedback_memory:
        ap.error('application objectives require --feedback')
    scheduler_cpus=os.sched_getaffinity(0)
    if a.pin_agent: os.sched_setaffinity(0,cpus)
    started=time.monotonic(); label='replay' if a.replay else 'live'; count=0
    with ExitStack() as stack:
        registry=Registry(); stack.callback(registry.close)
        act=Scx(cfg['profiles'],scheduler_cpus=scheduler_cpus) if a.backend=='scx' else DryRun(); stack.callback(act.close)
        weight=None
        if a.egress_helper: registry.add(EgressTool(a.cgroup,a.egress_helper))
        if a.apply_weight: weight=WeightTool(a.cgroup,cfg['weights']); registry.add(weight)
        if a.tool_plugin or a.skill_plugin:
            from .discovery import create
        if a.replay and a.tool_plugin: raise ValueError('replay cannot load live sensor plugins')
        plugin_options=cfg.get('plugin_options',{})
        for name in a.tool_plugin:
            registry.add(create('tools',name,plugin_options.get(name,{})))
        skill=create('skills',a.skill_plugin,plugin_options.get(a.skill_plugin,{})) if a.skill_plugin else LoadSkill(cfg['thresholds'])
        if not (a.skill_plugin or a.replay or a.fixed or a.offline or a.cgroup):
            from . import model_api
            skill=model_api.ModelSkill(skill,model_api.read_key())
        from .policy import build_policy
        skill, gate, _ = build_policy(a, cfg, cpus, registry, skill)
        if a.learning:
            group = Path(a.cgroup)
            inode = registry.tools['application'].inode
            verify_threads(group, inode, cpus, act.current)
            skill.changed_ns = time.monotonic_ns()
        engine = Engine(skill, gate, act)
        if a.fixed is not None: act.apply(a.fixed)
        sensor = None if a.replay else make_sensor(a, registry, cpus)
        source=replay(a.replay) if a.replay else None
        emit(event='ready',backend=a.backend,source=label,active=act.current,cpus=sorted(cpus or os.sched_getaffinity(0)),cgroup=a.cgroup)
        while not a.samples or count<a.samples:
            if source is not None:
                s=next(source,None)
                if s is None: break
                now=count*a.interval
            else:
                s=sensor.sample(a.interval); now=time.monotonic()-started
            if a.learning:
                verify_threads(group, inode, cpus, act.current)
            row=engine.step(s,now,a.fixed)
            if a.learning:
                row.update(**verify_threads(group, inode, cpus, row['active']))
            row['decision_source']='fixed' if a.fixed else getattr(skill,'origin','plugin' if a.skill_plugin else 'rules')
            if a.backend == 'scx':
                row['kernel_ops'] = act.ops()
                row['enable_seq'] = act.enable_seq()
            if a.feedback:
                row['verified_ns'] = time.monotonic_ns()
                skill.confirmed(row, row['verified_ns'])
                row['trial_blocked'] = skill.blocked
                if skill.assessment is not None:
                    row['transfer'] = skill.assessment
            if weight: weight.apply(row['active'])
            emit(event='sample',backend=a.backend,source=label,t=round(now,6),sample=asdict(s),**row); count+=1
    emit(event='closed',backend=a.backend,samples=count); return 0

def entry():
    def stop(*_): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try: return main()
    except KeyboardInterrupt: emit(event='interrupted'); return 130
    except (RuntimeError,OSError,ValueError,KeyError) as e:
        print('agent: '+str(e),file=sys.stderr,flush=True); return 2
if __name__=='__main__': sys.exit(entry())
