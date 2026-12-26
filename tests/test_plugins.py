# 用模拟入口点区分未安装、可实例化和版本不兼容的插件，不依赖机器上的插件清单。
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from oeagent.discovery import create
from oeagent.core import LoadSkill

class PluginTests(unittest.TestCase):
    @patch('oeagent.discovery._entries', return_value=[])
    def test_uninstalled_rejected(self,_):
        with self.assertRaises(ValueError): create('skills','unknown',{})
    def test_installed_skill(self):
        e=SimpleNamespace(name='rule',load=lambda:LoadSkill)
        with patch('oeagent.discovery._entries',return_value=[e]):
            self.assertEqual(create('skills','rule',dict(busy=.7,pressure=.1,wake_ms=2)).api_version,1)
    def test_version_check(self):
        e=SimpleNamespace(name='v2',load=lambda:lambda opts:SimpleNamespace(api_version=2))
        with patch('oeagent.discovery._entries',return_value=[e]):
            with self.assertRaises(ValueError):create('tools','v2',{})
