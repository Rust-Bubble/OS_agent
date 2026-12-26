"""A key-only model Skill. No external SDK, command execution or endpoint override."""
import http.client
import json
import socket
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .core import PROFILES

KEY_FILE = Path(__file__).resolve().parents[1] / 'configs' / 'api-key.txt'
PLACEHOLDER = 'YOUR_DEEPSEEK_API_KEY'
ENDPOINT = 'https://api.deepseek.com/chat/completions'
MODELS = {'flash': 'deepseek-flash', 'pro': 'deepseek-v4-pro'}
MODEL = MODELS['flash']
SYSTEM = ('You select a CPU scheduler profile for a Linux workload. Input consists only of aggregate numeric metrics: '
          'busy and cpu_pressure are fractions; wake_ms is agent timer lateness, not application P99. '
          'Choose latency if there is contention and late wakeups, throughput for sustained CPU saturation, '
          'or default for light load or uncertainty. Return exactly one JSON object, for example '
          '{"profile":"default"}. The only permitted values are default, throughput, latency. No explanation.')

class ApiError(Exception):
    """Safe status label; never attach raw server text, headers or credentials."""

# 模型请求不跟随重定向，避免将携带认证信息的请求转交给其他地址。
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_key(path=None):
    path = KEY_FILE if path is None else Path(path)
    try:
        with path.open('r', encoding='utf-8-sig') as f:
            key = f.read(1025).strip()
    except FileNotFoundError:
        return ''
    if not key or key == PLACEHOLDER:
        return ''
    validate_key(key)
    return key


def validate_key(key):
    if (not key or key == PLACEHOLDER or len(key) > 1024
            or not all(33 <= ord(c) <= 126 for c in key)):
        raise ValueError('expected one plain-text DeepSeek API key')


def save_key(key, path=None):
    validate_key(key)
    path = KEY_FILE if path is None else Path(path)
    # A private temporary file keeps the old key intact until the write succeeds.
    with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', dir=path.parent,
                                     prefix='.oeagent-key-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(key + '\n')
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def request_profile(key, sample, *, model=MODEL, opener=None):
    metrics = {'busy': round(sample.busy, 4), 'cpu_pressure': round(sample.pressure, 4),
               'wake_ms': round(sample.wake_ms, 3)}
    body = {'model': model, 'stream': False, 'thinking': {'type': 'disabled'},
            'max_tokens': 96, 'response_format': {'type': 'json_object'},
            'messages': [{'role': 'system', 'content': SYSTEM},
                         {'role': 'user', 'content': json.dumps(metrics, allow_nan=False)}]}
    try:
        result = json.loads(post_content(key, body, opener=opener))
        if not isinstance(result, dict) or set(result) != {'profile'} or result['profile'] not in PROFILES:
            raise ValueError('invalid profile')
        return result['profile']
    except (TypeError, ValueError, RecursionError):
        raise ApiError('invalid_response') from None


def post_content(key, body, *, opener=None):
    """Shared fixed-host transport; never exposes provider error text or auth headers."""
    req = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(), method='POST',
                                 headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    if opener is None:
        opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read(32769)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        raise ApiError('http_' + str(code)) from None
    except (TimeoutError, socket.timeout):
        raise ApiError('timeout') from None
    except (OSError, http.client.HTTPException):
        raise ApiError('network_error') from None
    if len(raw) > 32768:
        raise ApiError('oversized_response')
    try:
        choice = json.loads(raw)['choices'][0]
        if choice.get('finish_reason') != 'stop':
            raise ValueError('incomplete')
        content = choice['message']['content']
        if not isinstance(content, str) or not content.strip():
            raise ValueError('missing content')
        return content
    except (AttributeError, TypeError, KeyError, IndexError, ValueError, RecursionError):
        raise ApiError('invalid_response') from None


class ModelSkill:
    """Bounded frequency, decision provenance and deterministic offline recovery."""
    api_version = 1
    def __init__(self, rules, key, client=None, clock=None):
        self.rules, self._key = rules, key
        self.client, self.clock = client or request_profile, clock or time.monotonic
        self.next_call = 0.0
        self.cached = self.band = None
        self.error = None
        self.origin = 'rules'

    # 模型输出在策略接口内使用；它不是可在主机上执行的命令。
    def decide(self, sample):
        band, why = self.rules.decide(sample)
        if not self._key:
            self.origin = 'rules'
            return band, why
        now = self.clock()
        if now >= self.next_call:
            try:
                self.cached = self.client(self._key, sample)
                self.band, self.error = band, None
                self.next_call = self.clock() + 30
                self.origin = 'model'
                return self.cached, 'DeepSeek selected ' + self.cached
            except ApiError as exc:
                self.error = str(exc)
                self.cached = self.band = None
                self.next_call = self.clock() + (300 if self.error in ('http_401','http_402','http_403') else 60)
        if self.cached is not None and self.band == band:
            self.origin = 'model_cache'
            return self.cached, 'recent model decision for same load class'
        # A previous recommendation is no longer fresh once the workload changes.
        self.cached = self.band = None
        self.origin = 'rules_fallback'
        return band, (self.error or 'load_changed') + '; ' + why
