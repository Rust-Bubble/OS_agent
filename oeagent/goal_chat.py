"""Run the chat-bound goal in a single-threaded process with no model client."""
from copy import copy
import multiprocessing as mp

from .goal import run_goal


STAGES = {'tracking': '应用反馈', 'system_only': '系统观测', 'verify_trial': '验证试探',
          'interrupted': '观测中断', 'recovering': '重新采集', 'draining': '积压保护',
          'skip_trial': '经验拦截'}
STATUS = {'met': '达标', 'missed': '未达标', 'unknown': '证据不足'}


# 子进程只接收目标参数，通过管道报告阶段变化；不继承会话对象作为执行接口。
def _worker(options, inode, stop, output):
    # Only pass goal arguments across processes. Never serialize a chat session.
    with output:
        last_stage = None

        def emit(**event):
            nonlocal last_stage
            if event['event'] == 'sample':
                if event['action'] != 'switch' and last_stage == event['stage']:
                    return
                last_stage = event['stage']
            output.send(event)

        try:
            run_goal(options, emit, expected_inode=inode, stop=stop)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            output.send(dict(event='error', message=str(exc)))


def execute(options, targets, inode, stop_event, receive):
    args = copy(options)
    args.target_ms, args.min_progress = targets
    args.apply = inode is not None
    args.offline = True
    context = mp.get_context('spawn')
    stop = context.Event()
    reader, writer = context.Pipe(duplex=False)
    child = context.Process(target=_worker, args=(args, inode, stop, writer))
    with reader, writer:
        child.start()
        writer.close()
        try:
            while True:
                if stop_event.is_set():
                    stop.set()
                if reader.poll(.05):
                    try:
                        event = reader.recv()
                    except EOFError:
                        break
                    if event['event'] == 'error':
                        raise RuntimeError(event['message'])
                    receive(event)
        finally:
            stop.set()
            child.join()
            code = child.exitcode
            child.close()
    if code:
        raise RuntimeError('目标进程异常结束，请检查调度器状态')


def describe(result):
    verdict = result['assessment']
    counts = result['windows']
    misses = result['misses']
    mode = '执行，已恢复默认调度' if result['restored'] else '只读'
    if result['stopped']:
        mode += '，提前停止'
    text = (f"{mode}。最近 {verdict['available']}/{verdict['required']} 个有效窗，"
            f"{verdict['met']} 窗达标，结论为{STATUS[verdict['status']]}。")
    if verdict['available']:
        text += (f"窗口 P99 最高 {verdict['max_window_p99_ms']:.3f} ms，"
                 f"最低进度 {verdict['min_progress_per_s']:.1f}/秒。")
    elif 'reason' in verdict:
        text += f"原因 {verdict['reason']}。"
    text += (f"全程 {sum(counts.values())} 个有效窗，延迟超标 {misses.get('latency', 0)} 窗，"
             f"进度不足 {misses.get('progress', 0)} 窗。切换 {result['switches']} 次，"
             f"回滚 {len(result['rollbacks'])} 次，断报 {result['interruptions']} 次，"
             f"恢复观测 {result['recoveries']} 次。")
    last = result.get('last_decision')
    if last:
        text += f"末次候选 {last['desired']}，依据为 {last['reason']}。"
    if result['rollbacks']:
        text += '最近回滚依据为 ' + result['rollbacks'][-1]['reason']
    return text
