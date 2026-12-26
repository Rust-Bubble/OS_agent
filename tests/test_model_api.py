"""Independent offline tests; never read a real API key or contact the provider."""
# 使用离线替身检查请求和响应契约、限流回退及重定向处理，不依赖真实模型服务。
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from oeagent import model_api as api
from oeagent.__main__ import main
from oeagent.core import Sample, LoadSkill

SAMPLE=Sample(.90,.02,.1,{'secret_tool':{'path':'do-not-send'}})
IDLE=Sample(.05,.01,.1)
RULE=LoadSkill(dict(busy=.7,pressure=.12,wake_ms=2))

def wire(content='{"profile":"latency"}',finish='stop'):
    return json.dumps({'choices':[{'finish_reason':finish,'message':{'content':content}}]}).encode()

class Opener:
    def __init__(self,reply): self.reply=reply; self.request=None
    def open(self,req,timeout):
        self.request=req
        if isinstance(self.reply,Exception): raise self.reply
        return io.BytesIO(self.reply)

class ModelApiTests(unittest.TestCase):
    def test_input_placeholder_and_bom(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'key'; self.assertEqual(api.read_key(p),'')
            p.write_text(api.PLACEHOLDER); self.assertEqual(api.read_key(p),'')
            p.write_text('test-only\r\n',encoding='utf-8-sig');self.assertEqual(api.read_key(p),'test-only')
            p.write_text('x\ny');
            with self.assertRaises(ValueError):api.read_key(p)
    def test_wire_and_data_minimization(self):
        op=Opener(wire());self.assertEqual(api.request_profile('test-only',SAMPLE,opener=op),'latency')
        r=op.request; self.assertEqual(r.full_url,api.ENDPOINT);self.assertEqual(r.get_header('Authorization'),'Bearer test-only')
        b=json.loads(r.data);self.assertEqual(b['model'],api.MODEL);self.assertEqual(b['response_format'],{'type':'json_object'})
        self.assertEqual(set(json.loads(b['messages'][1]['content'])),{'busy','wake_ms','cpu_pressure'})
        self.assertNotIn(b'do-not-send',r.data);self.assertNotIn(b'test-only',r.data)
    def test_strict_output(self):
        for body in [wire('{"profile":"whatever"}'),wire('{"profile":"default","command":"x"}'),wire(''),wire(finish='length'),b'x'*32769,b'garbage']:
            with self.subTest(body=body[:40]),self.assertRaises(api.ApiError):api.request_profile('k',SAMPLE,opener=Opener(body))
    def test_sanitized_errors(self):
        for e,why in [(HTTPError(api.ENDPOINT,401,'secret response',None,None),'http_401'),(URLError('sensitive'),'network_error'),(TimeoutError('raw'),'timeout')]:
            with self.assertRaises(api.ApiError) as c:api.request_profile('k',SAMPLE,opener=Opener(e))
            self.assertEqual(str(c.exception),why)
    def test_no_key_no_request(self):
        skill=api.ModelSkill(RULE,'',lambda *_:self.fail('network'));self.assertEqual(skill.decide(SAMPLE)[0],'throughput');self.assertEqual(skill.origin,'rules')
    def test_cache_expires_and_load_change(self):
        now=[0];calls=[]
        def answer(*_):calls.append(1);return 'latency'
        skill=api.ModelSkill(RULE,'k',answer,lambda:now[0]);self.assertEqual(skill.decide(SAMPLE)[0],'latency');self.assertEqual(skill.origin,'model');now[0]=1
        skill.decide(SAMPLE);self.assertEqual(skill.origin,'model_cache');self.assertEqual(skill.decide(IDLE)[0],'default');self.assertEqual(skill.origin,'rules_fallback');self.assertEqual(len(calls),1)
        now[0]=31;skill.decide(IDLE);self.assertEqual(len(calls),2)
    def test_rate_limit_backoff_and_recover(self):
        now=[0];calls=[]
        def answer(*_):
            calls.append(1)
            if len(calls)==1:raise api.ApiError('http_429')
            return 'latency'
        skill=api.ModelSkill(RULE,'k',answer,lambda:now[0]);profile,why=skill.decide(SAMPLE);self.assertEqual(profile,'throughput');self.assertIn('http_429',why);now[0]=59;skill.decide(SAMPLE);self.assertEqual(len(calls),1)
        now[0]=60;self.assertEqual(skill.decide(SAMPLE)[0],'latency');self.assertEqual(skill.origin,'model')
    def test_check_and_run_from_key_file(self):
        with tempfile.TemporaryDirectory() as td:
            key=Path(td)/'key';key.write_text('unit-test-only');op=Opener(wire());output=io.StringIO()
            with patch.object(api,'KEY_FILE',key),patch('urllib.request.build_opener',return_value=op),redirect_stdout(output):
                self.assertEqual(main(['api-check']),0);self.assertEqual(main(['run','--samples','3','--interval','.02']),0)
            rows=[json.loads(x) for x in output.getvalue().splitlines()]; self.assertTrue(rows[0]['ok']); samples=[r for r in rows if r['event']=='sample'];self.assertEqual(samples[0]['decision_source'],'model');self.assertEqual(samples[0]['desired'],'latency');self.assertNotIn('unit-test-only',output.getvalue())
    def test_check_missing_key(self):
        with patch.object(api,'read_key',return_value=''),patch.object(api,'request_profile',side_effect=AssertionError),redirect_stdout(io.StringIO()):self.assertEqual(main(['api-check']),2)
    def test_offline_ignores_key(self):
        with patch.object(api,'read_key',side_effect=AssertionError),redirect_stdout(io.StringIO()):self.assertEqual(main(['run','--samples','1','--interval','.01','--offline']),0)
    def test_no_redirect(self):self.assertIsNone(api.NoRedirect().redirect_request(None,None,302,'',{},'https://example.org'))

    def test_goal_check_only_accepts_matching_objectives(self):
        for arg, expected in [('3.5 12000', 0), ('3.5 5000', 2)]:
            output = io.StringIO()
            response = json.dumps(dict(op='goal', arg=arg, text=''))
            with patch.object(api, 'read_key', return_value='unit-only'), patch.object(api, 'post_content', return_value=response), redirect_stdout(output):
                self.assertEqual(main(['api-check', '--goal']), expected)
            self.assertNotIn('unit-only', output.getvalue())
            self.assertFalse(json.loads(output.getvalue()).get('applied'))
