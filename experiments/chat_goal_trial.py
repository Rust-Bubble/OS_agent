"""Exercise model routing with a fixture and an actual Linux goal process."""
import argparse
import json
import multiprocessing as mp
from pathlib import Path
import time
from contextlib import nullcontext
from unittest.mock import patch

from benchmark import ROOT, workload_group
from goal_trial import worker
from oeagent import model_api
from oeagent.chat import Session
from oeagent.goal import add_goal_inputs, run_goal
from oeagent.linux import SCX


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


# 模型路由使用固定测试输入，目标任务仍通过 Linux 执行路径运行；两部分的证据不能混用。
def exercise(group, folder, online):
    parser = argparse.ArgumentParser()
    add_goal_inputs(parser)
    options = parser.parse_args(['--cgroup', str(group), '--reports-dir', str(folder), '--samples', '10'])
    options.apply = True
    options.target_ms = 10
    options.min_progress = 1e9
    try:
        run_goal(options, lambda **row: None, expected_inode=group.stat().st_ino + 1)
    except RuntimeError as exc:
        check('工作组已更换' in str(exc), str(exc))
    else:
        raise RuntimeError('replaced group accepted')
    key = model_api.read_key() if online else 'fixture'
    check(bool(key), 'DeepSeek is not configured')
    session = Session(json.loads((ROOT / 'configs/agent.json').read_text()), key=key, goal_options=options)
    result = dict(provider=model_api.MODEL if online else 'fixture', replaced_group_rejected=True, runs=[])
    response = json.dumps(dict(op='goal', arg='10 1000000000', text=''))
    try:
        transport = nullcontext() if online else patch.object(model_api, 'post_content', return_value=response)
        with transport as call:
            for action in ('preview', 'apply', 'offline', 'stop'):
                before = int((SCX / 'enable_seq').read_text())
                if action == 'preview':
                    message = session.handle('请诊断响应时间的第99百分位能否压在 10 毫秒以内，每秒处理 1000000000 块')
                    check(message.startswith('DeepSeek目标'), 'expected validated model goal')
                    if not online:
                        check(str(group) not in str(call.call_args) and str(folder) not in str(call.call_args), 'local paths sent')
                elif action == 'offline':
                    session.key = ''
                    message = session.handle('P99 不超过 10 毫秒，进度至少 1000000000')
                else:
                    message = session.handle('/apply')
                if action == 'stop':
                    deadline = time.monotonic() + 4
                    while int((SCX / 'enable_seq').read_text()) == before and time.monotonic() < deadline:
                        time.sleep(.01)
                    session.handle('/stop')
                session.worker.join(6)
                check(not session.worker.is_alive(), 'goal timed out')
                after = int((SCX / 'enable_seq').read_text())
                report = session.goal_report
                check(report and report['stopped'] == (action == 'stop'), session.handle('/result'))
                applied = action in ('apply', 'stop')
                check(report['restored'] is (True if applied else None), report)
                check(after - before == int(applied), 'unexpected scheduler attach count')
                check((SCX / 'state').read_text().strip() == 'disabled', 'scheduler not restored')
                check(report['target_ms'] == 10 and report['min_progress'] == 1e9, 'unexpected objectives')
                if action == 'apply':
                    check(report['rollbacks'] == 1 and report['switches'] == 2, report)
                result['runs'].append(dict(action=action, before=before, after=after, report=report,
                                           message=message, summary=session.handle('/result')))
            if not online:
                check(call.call_count == 1, 'unexpected provider calls')
            check('请先' in session.handle('/apply'), 'reused plan')
    finally:
        session.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--online', action='store_true', help='use one DeepSeek request for the synthetic goal')
    args = parser.parse_args()
    folder = args.out.resolve()
    check((SCX / 'state').read_text().strip() == 'disabled', 'need an idle sched_ext host')
    folder.mkdir(parents=True)
    ready, stop = mp.Event(), mp.Event()
    with workload_group(True) as group:
        child = mp.Process(target=worker, args=(group, 'chat', folder, ready, stop))
        child.start()
        try:
            check(ready.wait(3), 'worker not ready')
            result = exercise(group, folder, args.online)
        finally:
            stop.set()
            child.join(2)
            if child.is_alive():
                child.terminate()
                child.join()
        check(child.exitcode == 0, 'worker failed')
    (folder / 'complete.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print('chat', result['provider'], 'preview, apply, offline preview, early stop verified')


if __name__ == '__main__':
    main()
