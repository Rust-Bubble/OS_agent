# 覆盖中文意图路由、会话内的模型选择，以及目标预览与实际应用之间的绑定约束。
import json
import unittest
from unittest.mock import patch
from oeagent import dialogue as d, model_api
from oeagent.core import Sample
from oeagent.chat import Session

CFG=dict(thresholds=dict(busy=.7,pressure=.12,wake_ms=2), stable_samples=3,cooldown_s=5)
class Sensor:
    def sample(self,interval):return Sample(.02,.01,.15)

class ChatTests(unittest.TestCase):
    def setUp(self):
        self.s=Session(CFG,sensor=Sensor());self.addCleanup(self.s.close)
    def test_chinese_intent(self):
        for txt,val in [('帮我盯十秒',('watch','10')),('帮我观察二十三秒',('watch','23')),('帮我监控 2 秒',('watch','2')),('刚才真的改了系统吗？',('effect','')),('为什么不选吞吐优先？',('why','')),('现在机器忙吗？',('status','')),('改成吞吐优先',('policy','throughput')),('恢复自动',('policy','auto')),('／demo cpu',('demo','cpu'))]:
            self.assertEqual(d.local_intent(txt),val)
    def test_help_empty(self):self.assertIn('/watch',self.s.handle('/'));self.assertEqual(self.s.handle('  '),'')
    def test_metric_comparison_after_status(self):
        self.s.key = 'unit-test-only'
        self.assertIn('真实采样', self.s.handle('/status'))
        with patch.object(self.s.sensor, 'sample', side_effect=AssertionError), patch.object(
                model_api, 'post_content', side_effect=AssertionError):
            for question in ('CPU 压力和 CPU 利用率有什么区别？', 'CPU占用率与等待压力有何不同？',
                             'CPU PSI 和利用率怎么区分', 'CPU 压力和 CPU 利用率有什么区别？'):
                answer = self.s.handle(question)
                self.assertIn('PSI some', answer)
                self.assertIn('平均忙碌时间占比', answer)
                self.assertIn('指标解释', self.s.handle('/why'))
                self.assertIn('一个 CPU 核', self.s.handle('什么意思？'))
        self.assertIn('真实采样', self.s.handle('现在 CPU 利用率是多少？'))

    def test_session_models_and_request_bodies(self):
        self.assertIn('/models', self.s.handle('/help'))
        self.assertIn('离线', self.s.handle('/models'))
        self.s.key = 'unit-test-only'
        self.s.goal_options = object()
        answer = json.dumps(dict(op='answer', arg='', text='测试回答'))
        with patch.object(model_api, 'post_content', side_effect=[answer, answer, '{"profile":"default"}', answer]) as post:
            self.assertIn('deepseek-flash', self.s.handle('/models'))
            self.s.handle('/models Pro')
            self.assertIn('用法', self.s.handle('/models invalid'))
            self.assertIn('当前模型   deepseek-v4-pro', self.s.handle('/models'))
            post.assert_not_called()
            self.s.handle('讲讲调度公平性')
            self.s.handle('P99 不超过 2 ms，进度至少 100')
            self.s.handle('/advise')
            self.s.handle('/models flash')
            self.s.handle('讲讲调度公平性')
            self.assertEqual([call.args[1]['model'] for call in post.call_args_list],
                             ['deepseek-v4-pro'] * 3 + ['deepseek-flash'])

    def test_model_selection_is_local_and_session_scoped(self):
        self.s.handle('/models pro')
        other = Session(CFG, sensor=Sensor())
        self.addCleanup(other.close)
        self.assertEqual(other.model, 'deepseek-flash')
        with patch.object(model_api, 'post_content', return_value=json.dumps(dict(op='models', arg='flash', text=''))):
            self.s.key = 'unit-test-only'
            self.assertIn('invalid_chat_response', self.s.handle('换个模型'))
        self.assertEqual(self.s.model, 'deepseek-v4-pro')

    def test_bad_args(self):
        for txt in ['/watch -1','/watch 301','/watch 1.2','/policy','/policy all','/status shell','/demo unknown','/nope','/exit now']:
            self.assertTrue(any(s in self.s.handle(txt) for s in ('用法','未知命令')));self.assertFalse(self.s.closed)
    def test_status_and_why(self):
        self.assertIn('还没有判断依据',self.s.handle('/why'));a=self.s.handle('/status');self.assertIn('CPU 2.0%',a);self.assertIn('CPU 2.0%',self.s.handle('/why'));self.assertIn('真实采样',self.s.handle('/history'))
    def test_demo_does_not_change_policy(self):
        self.s.handle('/policy throughput');a=self.s.handle('/demo latency');self.assertIn('默认 → 延迟优先',a);self.assertIn('延迟优先 → 默认',a);self.assertEqual(self.s.engine.actuator.current,'throughput');self.assertEqual(self.s.mode,'throughput');self.assertIn('场景回放',self.s.handle('/why'));self.assertIn('当前没有工作组写入记录',self.s.handle('刚才真的改了系统吗？'))
    def test_demo_cpu_and_auto(self):
        self.assertIn('默认 → 吞吐优先',self.s.handle('/demo cpu'));self.s.handle('/policy latency');self.s.handle('/policy auto');self.assertEqual(self.s.mode,'auto');self.assertEqual(self.s.engine.actuator.current,'latency')
    def test_watch_lifecycle_real(self):
        live=Session(CFG);self.addCleanup(live.close);self.assertIn('后台',live.handle('/watch 1'));self.assertIn('已经',live.handle('/watch 2'));self.assertIn('/exit',live.handle('/help'));live.worker.join(3);self.assertFalse(live.worker.is_alive());self.assertIn('1 个样本',live.handle('/why'));self.assertIn('监控摘要',live.handle('/history'))
    def test_stop_and_exit_real(self):
        live=Session(CFG);self.addCleanup(live.close);live.handle('/watch 60');self.assertIn('已停止',live.handle('/stop'));self.assertFalse(live.worker.is_alive());live.handle('/watch 60');live.handle('/exit');self.assertFalse(live.worker.is_alive());self.assertTrue(live.closed)
    def test_offline_and_privacy(self):
        self.s.router=lambda *a:self.fail('must not contact provider');self.assertIn('离线',self.s.handle('给我讲讲调度器的公平性'));self.assertIn('未发送',self.s.handle('sk-'+'z'*18));self.assertFalse(self.s.turns);self.assertIn('不是 CPU 在等磁盘',self.s.handle('CPU 等待压力是什么？'))
    def test_online_routes_with_context(self):
        key='test-credential-not-real';self.s.key=key
        self.s.handle('/demo cpu')
        with patch.object(model_api,'post_content',return_value=json.dumps(dict(op='status',arg='',text=''))) as client:
            self.assertIn('真实采样', self.s.handle('请对现在的机器做一次体检'));payload=json.loads(client.call_args.args[1]['messages'][1]['content']);self.assertIn('场景回放',str(payload['evidence']));self.assertNotIn(key,str(payload))
        with patch.object(model_api,'post_content',return_value=json.dumps(dict(op='answer',arg='',text='队列中是等待调度的任务。'))) as client:
            self.assertIn('模型解释',self.s.handle('那排队指什么呢'));self.assertTrue(json.loads(client.call_args.args[1]['messages'][1]['content'])['turns'])
    def test_model_malformed_and_disallowed(self):
        self.s.key='test-token';
        for obj in [dict(op='exec',arg='anything',text=''),dict(op='exit',arg='',text=''),dict(op='policy',arg='xyz',text=''),dict(op='watch',arg='999',text=''),{'op':'answer'}]:
            with patch.object(model_api,'post_content',return_value=json.dumps(obj)):self.assertIn('invalid_chat_response',self.s.handle('请判断一下'))
        self.assertFalse(self.s.closed);self.assertEqual(self.s.mode,'auto')
    def test_api_failure_and_advise(self):
        self.s.key='unused';
        with patch.object(model_api,'post_content',side_effect=model_api.ApiError('timeout')):
            self.assertIn('本地指令仍可用',self.s.handle('复杂问题'));self.assertIn('本地建议',self.s.handle('/advise'));self.assertIn('真实采样',self.s.handle('/status'))
        with patch.object(model_api,'request_profile',return_value='latency'):
            self.assertIn('模型建议',self.s.handle('/advise'));self.assertEqual(self.s.engine.actuator.current,'default')


class GoalChatTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(CFG, key='test-only', sensor=Sensor(), goal_options=object())
        self.addCleanup(self.session.close)

    def test_goal_routes_require_binding_and_user_supplied_numbers(self):
        question = 'P99 2.5 毫秒，进度至少 10500'
        for op, arg, bound in [('goal', '10 10500', True), ('goal', '10500 2.5', True),
                               ('goal', '2.5 10500', False), ('apply', '', True),
                               ('goal', '2.5 10500 /tmp/file', True)]:
            response = json.dumps(dict(op=op, arg=arg, text=''))
            with patch.object(model_api, 'post_content', return_value=response):
                with self.assertRaises(model_api.ApiError):
                    d.remote_intent('test', question, {'goal_bound': bound}, [])

    def test_offline_and_timeout_parse_the_same_goal(self):
        with patch.object(self.session, 'start_goal', return_value='ok') as start:
            with patch.object(model_api, 'post_content', side_effect=model_api.ApiError('timeout')) as call:
                self.assertEqual(self.session.handle('P99 2.5 毫秒，进度至少 10500'), 'ok')
                self.session.key = ''
                self.assertEqual(self.session.handle('P99 2.5 毫秒，进度至少 10500'), 'ok')
                self.assertEqual(call.call_count, 1)
            self.assertEqual(start.call_count, 2)
            start.assert_called_with((2.5, 10500.0))

    def test_model_goal_only_previews_and_local_apply_consumes_inode_once(self):
        calls = []

        def execute(options, targets, inode, stop, emit):
            calls.append((targets, inode))
            emit(dict(event='plan', inode=17, metrics='application', selected={'FeedbackTool': 'test'},
                      cgroup='/private/group', capabilities={'blockers': []}, mode='apply' if inode else 'observe'))
            emit(dict(event='result', assessment=dict(status='met', available=3, required=3, met=3,
                      max_window_p99_ms=1, min_progress_per_s=11000), windows={'met': 3}, misses={},
                      switches=0, interruptions=0, recoveries=0, rollbacks=[], restored=True if inode else None, stopped=False))

        response = json.dumps(dict(op='goal', arg='2.5 10500', text=''))
        with patch('oeagent.goal_chat.execute', side_effect=execute), patch.object(model_api, 'post_content', return_value=response):
            self.assertIn('DeepSeek', self.session.handle('请评估百分之九十九的响应能否在 2.5 毫秒内完成，每秒做完 10500 个'))
            self.session.worker.join(2)
            self.assertIn('只读', self.session.handle('/result'))
            self.assertNotIn('/private', str(self.session.evidence()))
            self.assertIn('执行', self.session.handle('/apply'))
            self.session.worker.join(2)
            self.assertIn('已恢复', self.session.handle('/why'))
            self.assertIn('请先', self.session.handle('/apply'))
        self.assertEqual(calls, [((2.5, 10500), None), ((2.5, 10500), 17)])
