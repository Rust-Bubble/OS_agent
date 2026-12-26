"""Verify actual weight writes only in an empty disposable child cgroup."""
# 真实权重写入仅针对临时空子组；此测试不同于模拟执行器的单元测试。
from pathlib import Path
import json, sys, tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from oeagent.plugins import WeightTool
from oeagent.linux import CGROOT

def main():
    group=None;tool=None
    try:
        group=Path(tempfile.mkdtemp(prefix='oeagent-weight-',dir=CGROOT)); tool=WeightTool(group,{'latency':200}); before=tool.original
        tool.apply('latency'); active=tool.read()['cpu_weight'];tool.close();after=tool.read()['cpu_weight']
        if active!=200 or after!=before:raise AssertionError('kernel value mismatch')
        print(json.dumps(dict(before=before,active=active,restored=after)));return 0
    except (PermissionError,FileNotFoundError) as e: print('UNAVAILABLE:',e,file=sys.stderr);return 77
    finally:
        if tool:tool.close()
        if group:group.rmdir()
if __name__=='__main__':sys.exit(main())
