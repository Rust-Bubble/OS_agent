"""Interactive control plane. Live, synthetic and model facts stay separate."""
import json
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path

from .core import Engine, Gate, LoadSkill, Registry, Sample
from . import capability_help
from .linux import ProcSensor
from .scx import DryRun
from . import dialogue as dlg, goal_chat, model_api, govern, workloads, console_style as ui

ROOT = Path(__file__).resolve().parents[1]
NAMES = {'default':'默认','throughput':'吞吐优先','latency':'延迟优先','auto':'自动'}

def metrics(s):
    return f'CPU {s.busy:.1%}，CPU 等待压力 {s.pressure:.1%}，唤醒迟到 {s.wake_ms:.2f} ms'

class Session:
    def __init__(self, cfg, key='', sensor=None, router=None, goal_options=None):
        self.cfg, self.key = cfg, key
        self.goal_options = goal_options
        self.pending_goal = None
        self.goal_report = None
        self.goal_text = '还没有目标任务记录。'
        self.sensor = sensor or ProcSensor(Registry())
        self.rules = LoadSkill(cfg['thresholds'])
        self.engine = self.make_engine()
        self.mode = 'auto'
        self.model = model_api.MODEL
        self.router = router or self.route_question
        self.records, self.turns = deque(maxlen=100), deque(maxlen=4)
        self.notices = queue.Queue()
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.worker = None
        self.goal_selection = {}
        self.goal_sampling = False
        self.watch_fact = self.focus = None
        self.focus_watch = False
        self.closed = False
        self.job_events = deque(maxlen=9000)
        self.control_live = False
        self.last_control = ''
        self.control_focus = False

    def route_question(self, key, question, evidence, turns):
        return dlg.remote_intent(key, question, evidence, turns, model=self.model)

    def make_engine(self):
        return Engine(self.rules, Gate(self.cfg['stable_samples'], self.cfg['cooldown_s']), DryRun())

    def record(self, source, text):
        with self.lock:
            self.records.append((time.strftime('%H:%M:%S'),source,text))

    # 将后续会话操作绑定到选定工作组；绑定目标和执行策略是两个不同步骤。
    def focus_on(self, source, text, follow_watch=False):
        with self.lock:
            self.control_focus = False; self.focus = (source,text)
            self.focus_watch = follow_watch
            self.record(source,text)

    def evidence(self):
        with self.lock:
            focus = ('真实监控',self.watch_fact) if self.focus_watch and self.watch_fact else self.focus
            return {'goal_bound': self.goal_options is not None, 'goal': self.goal_report,
                    'backend':'系统观察只读；管控结果见已回读记录','mode':NAMES[self.mode],
                    'host_recommendation':NAMES[self.engine.actuator.current],
                    'focus':focus,'last_watch':self.watch_fact,'recent':list(self.records)[-5:]}

    def reason(self, s, profile):
        if profile=='latency':return f'CPU 等待压力达到 {self.rules.psi:.0%}，且唤醒迟到达到 {self.rules.wake:g} ms。'
        if profile=='throughput':return f'CPU 忙碌率达到 {self.rules.busy:.0%}，且没有优先处理延迟的信号。'
        return '既未达到持续计算的忙碌阈值，也未同时触发争用与唤醒延迟条件。'

    def status(self):
        s=self.sensor.sample(.2); profile,_=self.rules.decide(s)
        with self.lock:
            text=f'{metrics(s)}。建议：{NAMES[profile]}。{self.reason(s,profile)}'
            self.focus_on('真实采样',text)
            state='工作组管控中' if self.control_live else '系统观测'
        return ui.panel('系统概览  /  真实采样',[metrics(s),f'策略建议   {NAMES[profile]}  ·  {self.reason(s,profile)}',f'工作模式   {state}  |  偏好：{NAMES[self.mode]}'])

    def workload_list(self):
        rows=workloads.scan();lines=['PID      进程 / 单核用量 / 活动类型']
        for pid,name,f,p in rows:
            lines.append(f'{pid:<8} {name}   {f.cores:.2f} 核   {p.kind}')
        lines+=['','短窗观测；1.00 核表示占满一个逻辑核。']
        # Process names stay local: do not append the listing to model context.
        self.focus_on('进程发现',f'完成一次进程扫描，显示 {len(rows)} 个目标；仅观测，未调整权重。')
        return ui.panel('工作负载  /  按 CPU 用量排序',lines)

    def start_goal(self, targets=None, source='本地'):
        if self.goal_options is None:
            return '请在启动 chat 时用 --cgroup 绑定目标工作组，可加 --feedback 指定应用报告。'
        if self.worker and self.worker.is_alive():
            return '已有后台任务，请等待结束或输入 /stop。'
        apply = targets is None
        inode = None
        if apply:
            if self.pending_goal is None:
                return '请先用 /goal 2.5 10500 完成一次只读诊断，确认目标和执行条件。'
            targets, inode = self.pending_goal
        self.pending_goal = self.goal_report = None
        with self.lock:
            self.goal_selection = {}
            self.goal_sampling = False
        self.stop_event.clear()
        mode = '执行' if apply else '只读诊断'
        title = f'{source}目标 · {mode} · P99 ≤ {targets[0]:g} ms，进度 ≥ {targets[1]:g}/秒'
        self.goal_text = title
        self.focus_on('应用目标', title)
        self.control_live = apply
        if apply:
            self.last_control = '正在检查目标与调度器。'

        def run():
            plan = result = None

            def receive(event):
                nonlocal plan, result
                if event['event'] == 'plan':
                    plan = event
                    with self.lock:
                        self.goal_selection = dict(plan['selected'])
                    tools = '、'.join(plan['selected'])
                    message = '选用 ' + tools
                    if plan['metrics'] == 'system_only':
                        message += '。仅有系统指标，应用目标无法判定。'
                    if plan['capabilities']['blockers']:
                        message += '。执行受阻，' + '，'.join(plan['capabilities']['blockers'])
                elif event['event'] == 'result':
                    result = event
                    return
                else:
                    if event['event'] == 'sample':
                        with self.lock:
                            self.goal_sampling = True
                    message = goal_chat.STAGES[event['stage']] + ' · ' + event['reason']
                    learning = event.get('learning', {})
                    if 'matches' in learning:
                        message += (f" · 相似试探 {learning['matches']} 次，改善 {learning['gains']} 次，"
                                    f"置信分 {learning['confidence']:.2f}，剩余探索 {learning['remaining']} 次")
                    if learning.get('mode') == 'record':
                        message += ' · 已记录进度改善' if learning['gain'] else ' · 已记录试探失败'
                    if event['action'] == 'switch':
                        message += ' · 内核回读 ' + (event['kernel_ops'] or 'default')
                        self.last_control = message
                self.goal_text = title + '。' + message
                self.focus_on('目标进展', message)
                self.notices.put(message)

            try:
                goal_chat.execute(self.goal_options, targets, inode, self.stop_event, receive)
                if not result or not plan:
                    raise RuntimeError('缺少最终核验结果')
                text = goal_chat.describe(result)
                if not apply and not result['stopped'] and not plan['capabilities']['blockers']:
                    self.pending_goal = targets, plan['inode']
                    text += ' 输入 /apply 对同一工作组执行本次目标。'
                self.goal_report = {k: result[k] for k in ('assessment', 'windows', 'misses', 'switches',
                                                           'interruptions', 'recoveries', 'restored', 'stopped')}
                self.goal_report.update(last_decision=result.get('last_decision'),
                                        target_ms=targets[0], min_progress=targets[1],
                                        rollbacks=len(result['rollbacks']), mode=plan['mode'])
            except (RuntimeError, OSError, ValueError) as exc:
                # File names and other local diagnostics belong only on the terminal.
                self.notices.put('本机诊断 · ' + dlg.clean(exc))
                text = '目标任务未完成，请查看本机诊断。'
            finally:
                self.control_live = False
            self.goal_text = title + '。' + text
            if apply:
                self.last_control = self.goal_text
            self.focus_on('目标结果', self.goal_text)
            self.notices.put(self.goal_text)

        self.worker = threading.Thread(target=run, name='oeagent-goal')
        self.worker.start()
        return title + '。输入 /result 查看进度，/stop 提前结束。'

    def start_job(self,op,arg):
        if self.worker and self.worker.is_alive():return '已有后台任务；先用 /stop 停止，再启动新任务。'
        self.stop_event.clear();self.job_events.clear(); self.last_control='正在准备工作组。'
        self.focus_on('工作组管控',self.last_control);self.control_focus=True
        def on_event(ev):
            with self.lock:
                self.job_events.append(dict(ev))
                if ev['event']=='observe':return
                msg=govern.describe(ev);self.last_control=msg
                self.control_live=ev['event']!='restore'
                self.record('工作组管控',msg)
                if self.control_focus:self.focus=('工作组管控',msg)
                self.notices.put(ui.panel({'start':'管控开始','write':'策略生效  /  cgroup v2','restore':'权重恢复'}[ev['event']],[msg]))
        def run():
            try:
                if op=='run':govern.field_trial(arg,self.stop_event,on_event,lambda:self.mode)
                else:
                    group,seconds=arg.split();govern.control(govern.CGROOT/group,int(seconds),self.stop_event,on_event,lambda:self.mode)
                with self.lock:
                    writes=[e for e in self.job_events if e['event']=='write'];kinds=list(dict.fromkeys(e['kind'] for e in self.job_events if 'kind' in e))
                    msg=' → '.join(kinds) or '无可用样本';msg+=f'。内核确认 {len(writes)} 次策略写入。'
                    if writes:
                        chain=[writes[0]['before']]+[e['actual'] for e in writes];msg+='权重：'+' → '.join(map(str,chain))+'。'
                        msg+=' 最近一次依据：'+govern.describe(writes[-1]).replace('\n',' ')+'。'
                    msg+=self.last_control
                    self.last_control=msg;self.record('管控摘要',msg)
                    if self.control_focus:self.focus=('管控摘要',msg)
            except (ValueError,OSError,RuntimeError) as exc:
                name={PermissionError:'权限不足',FileNotFoundError:'目标工作组或 CPU 控制器不存在',BlockingIOError:'工作组正被占用'}.get(type(exc),str(exc))
                self.last_control='管控中止：'+name;self.record('管控异常',self.last_control)
                if self.control_focus:self.focus=('管控异常',self.last_control)
            finally:
                self.control_live=False;self.notices.put(ui.panel('任务结束',[self.last_control]))
        self.worker=threading.Thread(target=run,name='oeagent-controller');self.worker.start()
        return '后台任务已提交。输入 /why 查看依据，/stop 可提前结束。'

    def policy(self,arg):
        with self.lock:
            old=self.engine.actuator.current; self.mode=arg
            self.engine.gate=Gate(self.cfg['stable_samples'],self.cfg['cooldown_s'])
            if arg=='auto':
                text=f'已恢复自动判断，当前系统建议为{NAMES[old]}；在 /watch 期间按新样本决定是否切换。'
            else:
                self.engine.actuator.apply(arg)
                text=f'按你的指令锁定{NAMES[arg]}。会话建议：{NAMES[old]} → {NAMES[arg]}，此设置影响专用工作组的下一次决策。'
            self.focus_on('手动设置',text)
        return text

    # 演示使用合成观测，输出不能作为当前机器的实测证据。
    def demo(self, arg):
        # A private actuator and virtual clock; replay never leaks into live policy.
        eng=self.make_engine(); n=self.cfg['stable_samples']; cool=self.cfg['cooldown_s']
        s=Sample(.94,.04,.2) if arg=='cpu' else Sample(.82,.31,5.)
        expected,_=self.rules.decide(s); start=eng.actuator.current
        for i in range(n): row=eng.step(s,float(i))
        high=row['active']; idle=Sample(.05,.01,.1)
        for i in range(n): row=eng.step(idle,n+cool+i)
        text=(f'基线：{NAMES[start]}。\n  ① 注入 {n} 个相同样本：{metrics(s)}。{self.reason(s,expected)}'
              f'回放建议 {NAMES[start]} → {NAMES[high]}。\n  ② 负载回落并经过冷却后：{NAMES[high]} → {NAMES[row["active"]]}。')
        with self.lock:
            self.focus_on('场景回放',text.replace('\n',' '))
            active=NAMES[self.engine.actuator.current]
        return '【场景回放 · 合成数据】'+text+f'\n  回放结束；当前系统建议仍为{active}。'

    def watch(self, seconds):
        if self.worker is not None and self.worker.is_alive():return '已经在观察；可以继续提问，或用 /stop 提前结束。'
        self.stop_event.clear();self.watch_fact=None
        self.focus_on('真实监控',f'开始观察 {seconds} 秒，尚未获得新样本。',True)
        self.worker=threading.Thread(target=self._watch_loop,args=(seconds,),name='oeagent-watch')
        self.worker.start()
        return f'开始在后台观察 {seconds} 秒。只提示建议变化和最终摘要，你可以继续输入。'

    def _watch_loop(self,seconds):
        start=time.monotonic();end=start+seconds;values=[];switches=0
        try:
            while not self.stop_event.is_set():
                left=end-time.monotonic()
                if left<.015:break
                s=self.sensor.sample(min(1.,left))
                with self.lock:
                    if self.stop_event.is_set():break
                    manual=self.mode!='auto'
                    row=self.engine.step(s,time.monotonic(),self.mode if manual else None)
                    why='你手动锁定了策略。' if manual else self.reason(s,row['desired'])
                    action={'hold':'与当前策略相同','debounce':'等待更多连续样本','cooldown':'等待冷却','switch':'建议已更新，系统未写入'}[row['action']]
                    self.watch_fact=f'{metrics(s)}；候选{NAMES[row["desired"]]}，{action}。{why}'
                    values.append(s.busy)
                    if row['action']=='switch':
                        switches+=1; msg=f'{NAMES[row["before"]]} → {NAMES[row["active"]]}。'+self.watch_fact
                        self.record('系统建议变化',msg); self.notices.put('【系统监控 · 建议变化】'+msg)
        except (RuntimeError,OSError,ValueError) as e:
            msg=f'采样失败（{type(e).__name__}），已结束本轮观察。';self.record('监控异常',msg);self.notices.put(msg)
        finally:
            with self.lock:
                state='提前停止' if self.stop_event.is_set() else '结束'
                msg=f'观察{state}：{len(values)} 个样本，建议变化 {switches} 次。'
                if values:msg+=f'平均 CPU {sum(values)/len(values):.1%}，峰值 {max(values):.1%}。'
                if self.watch_fact:self.watch_fact=msg+' 最近一次：'+self.watch_fact
                else:self.watch_fact=msg
                self.record('监控摘要',msg);self.notices.put('【真实监控】'+msg)

    def stop(self):
        if not self.worker or not self.worker.is_alive():return '现在没有正在运行的观察任务。'
        self.stop_event.set();self.worker.join();return '后台观察已停止。'

    def close(self):
        self.stop();self.engine.actuator.close();self.closed=True

    def task_capabilities(self):
        with self.lock:
            worker = self.worker
            if not worker or not worker.is_alive():
                return ['当前会话无后台观测或管控任务。']
            if worker.name == 'oeagent-watch':
                return ['系统观测 · ProcSensor 采样、LoadSkill 给出建议。']
            if worker.name == 'oeagent-controller':
                if self.control_live:
                    return ['工作组管控 · 当前在监测负载并按条件调整 cgroup v2 cpu.weight。']
                return ['工作组管控 · 正在准备或收尾。']
            if not self.goal_selection:
                return ['应用目标 · 正在检查目标并生成能力清单。']
            phase = '应用目标已开始采样' if self.goal_sampling else '应用目标已生成计划，等待采样'
            return [phase + ' · 本次计划选用：', *(
                f'{name} · {purpose}' for name, purpose in self.goal_selection.items())]

    def do(self,op,arg='',text=''):
        if op=='exit':self.close();return '已退出，后台观察已结束。'
        if op=='help':return dlg.MENU
        if op == 'tool':
            return capability_help.tools(self.task_capabilities())
        if op == 'skills':
            return capability_help.guide(arg)
        if op == 'models':
            if arg:
                self.model = model_api.MODELS[arg]
            lines = [f'当前模型   {self.model}（仅本次会话）']
            lines.extend(f'/models {name}   {model}' for name, model in model_api.MODELS.items())
            if not self.key:
                lines.append('当前为离线会话，仅本地指令可用。')
            return ui.panel('DeepSeek 模型', lines)
        if op == 'goal':
            return self.start_goal(tuple(map(float, arg.split())))
        if op == 'apply':
            return self.start_goal()
        if op == 'result':
            return self.goal_text
        if op=='status':return self.status()
        if op=='watch':return self.watch(int(arg))
        if op=='stop':return self.stop()
        if op=='demo':return self.demo(arg)
        if op=='policy':return self.policy(arg)
        if op=='history':
            with self.lock: rows=list(self.records)[-12:]
            return ('最近的会话记录（最多显示 12 条）：\n'+'\n'.join(f'  {t} [{src}] {v}' for t,src,v in rows)) if rows else '本次会话还没有记录。先试 /status。'
        if op=='why':
            focus=self.evidence()['focus']
            return ('依据上一次的【'+focus[0]+'】记录：'+focus[1]) if focus else '还没有判断依据。先问“现在机器忙吗？”，再问我原因。'
        if op=='effect':return self.last_control or '当前没有工作组写入记录。系统观测只提供建议。'
        if op=='workloads':return self.workload_list()
        if op in ('run','manage'):return self.start_job(op,arg)
        if op == 'metric' and arg == 'compare':
            explanation = ('CPU 利用率看处理器有多忙，表示所观测逻辑核的平均忙碌时间占比。'
                           'CPU 压力（PSI some）看任务等了多久，表示采样期间至少一个可运行任务在等 CPU 的时间占比。'
                           '例如四核各跑一个计算任务时，利用率可接近 100%，压力仍可接近 0%。'
                           '再加入一个持续计算的任务，利用率仍接近 100%，排队压力却会上升。')
            self.focus_on('指标解释', explanation)
            return explanation
        if op=='metric':
            return {'psi':'CPU 等待压力不是 CPU 在等磁盘：它是采样期间，至少一个可运行任务在等 CPU 的时间占比。例如 1 秒里有 100 毫秒有任务排队，压力约为 10%。', 'wake':'唤醒迟到量是 Agent 实际醒来的时刻，比计划唤醒时刻晚了多少毫秒。它反映调度延迟的一条线索，不是应用的 P99。', 'busy':'CPU 忙碌率是所观察逻辑核的非空闲时间占比。全机平均值低，不代表每个核都空闲。'}[arg]
        if op=='greet':return '你好。想看这台机器现在忙不忙，还是想演示一次策略切换？'
        if op=='answer':return '【模型解释】'+text
        if op=='advise':
            s=self.sensor.sample(.2);result=None; why='未启用模型'
            if self.key:
                try:result=model_api.request_profile(self.key, s, model=self.model)
                except model_api.ApiError as e:why=str(e)
            if result is None:
                result,_=self.rules.decide(s);src='本地建议'; why=why+'，按本地规则判断。'+self.reason(s,result)
            else:src='模型建议';why='模型返回的是策略名，不包含推理过程。'
            msg=f'{metrics(s)}。建议{NAMES[result]}；{why} 本次只建议，不切换。'
            self.focus_on(src,msg);return f'【{src}】'+msg
        raise ValueError('未知操作。')

    def handle(self,raw):
        raw=raw.strip()
        if not raw:return ''
        if len(raw)>1000:return '输入过长，请将问题控制在 1000 字以内。'
        if re.search(r'(?i)sk-[\w-]{12,}|bearer\s+[\w.-]{8,}',raw) or (self.key and self.key in raw):return '请不要在对话中粘贴密钥。这条输入未发送，也不会写入会话记录。'
        try:
            if raw.strip().lower()=='/advise' or raw.strip('？?。') in ('问问模型','让模型判断一下','模型建议呢','你会怎么选'):
                return self.do('advise')
            if raw.strip(' 。！？?!') in ('什么意思', '什么意思啊', '没听懂', '举个例子'):
                focus = self.evidence()['focus']
                if focus and focus[0] == '指标解释':
                    return ('想象只有一个 CPU 核。一个任务一直运行，利用率接近 100%，没有其他任务排队，压力接近 0%。'
                            '两个任务都想一直运行，利用率仍接近 100%，但总有一个在排队，压力也接近 100%。')
            explicit = None
            if not raw.startswith('/') and self.goal_options is not None:
                explicit = dlg.goal_intent(raw)
            if explicit and not self.key:
                return self.do(*explicit)
            intent = None if explicit else dlg.local_intent(raw)
            if intent:
                result=self.do(*intent)
                if not raw.startswith('/') and intent[0] not in ('exit','help','history','workloads'):
                    self.turns.append({'问':raw,'答':result[:400]})
                return result
            if not self.key:return '当前是离线对话，我没有认出这个说法。可以说“帮我盯十秒”“为什么没切”，或输入 / 看命令。'
            try:
                op,arg,text=self.router(self.key,raw,self.evidence(),self.turns)
            except model_api.ApiError:
                if explicit:
                    return self.do(*explicit)
                raise
            if op == 'goal':
                dlg.validated(op, arg)
                return self.start_goal(tuple(map(float, arg.split())), source='DeepSeek')
            if op == 'apply':
                raise model_api.ApiError('invalid_chat_response')
            if explicit and op != 'answer':
                return self.do(*explicit)
            result=self.do(op,arg,text)
            self.turns.append({'问':raw,'答':result[:400]})
            return result
        except model_api.ApiError as e:return f'模型暂不可用（{e}）。本地指令仍可用，例如 /status 或 /watch 10。'
        except ValueError as e:return str(e)
        except (OSError,RuntimeError) as e:return f'操作未完成（{type(e).__name__}），请检查 Linux 采样接口；会话仍可继续。'


def configure_api_key(session, console, line, offline):
    if line.strip().lower() != '/apikey':
        return '请输入 /apikey，再在隐藏输入提示中粘贴 Key。'
    if offline:
        return '当前以 --offline 启动。使用 python3 -m oeagent chat 启动后可配置 DeepSeek。'
    try:
        key = console.read_secret('DeepSeek API Key（隐藏输入，回车保存，留空取消）：').strip()
    except (KeyboardInterrupt, EOFError):
        return '已取消，保留原配置。'
    except OSError:
        return '请在支持隐藏输入的交互终端中使用 /apikey。'
    if not key:
        return '已取消，保留原配置。'
    try:
        model_api.save_key(key)
    except ValueError:
        return 'Key 格式无效，请只粘贴一行 DeepSeek API Key。'
    except OSError:
        return '保存失败，请检查当前账户是否能写入 configs 目录。原配置仍可使用。'
    session.key = key
    return 'DeepSeek API Key 已保存并生效。下次启动将自动读取，输入 /apikey 可更换。'


def launch(offline=False, goal_options=None):
    from .terminal import Console
    note=''
    try:key='' if offline else model_api.read_key()
    except (OSError,ValueError):key='';note='密钥配置不可用，已转离线。'
    cfg=json.loads((ROOT/'configs/agent.json').read_text());session=Session(cfg,key,goal_options=goal_options)
    console=Console(session.notices)
    print(ui.home(connected=bool(key)),flush=True)
    if not offline and not key:
        print('  输入 /apikey 配置 DeepSeek。', flush=True)
    if goal_options:
        print(f'目标工作组 {goal_options.cgroup} · 输入 /goal 2.5 10500 只读诊断。', flush=True)
    if note:print(note,flush=True)
    # Prompt is rendered by Console.
    try:
        while not session.closed:
            line=console.read()
            if line is None:break
            command = line.strip().lower().split(maxsplit=1)
            if command and command[0] == '/apikey':
                reply = configure_api_key(session, console, line, offline)
            else:
                reply = session.handle(line)
            if reply:print(ui.message(reply),flush=True)
    except KeyboardInterrupt:print('\n会话已中断。',flush=True)
    finally:session.close();console.close()
    return 0
