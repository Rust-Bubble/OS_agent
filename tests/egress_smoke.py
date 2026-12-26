"""Optional Linux integration test: attach an allow-only BPF counter to a disposable
cgroup. Only this test's loopback sender is moved; no existing task/group is edited.
Run as a user with cgroup delegation + BPF privileges. Exit 77 means unavailable.
"""
# 真实内核冒烟测试：只把本测试的发送进程移入临时 cgroup，验证出站计数而不改动既有工作负载。
import argparse,json,os,subprocess,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from oeagent.plugins import EgressTool
from oeagent.linux import CGROOT

def main():
    p=argparse.ArgumentParser();p.add_argument('helper');a=p.parse_args(); group=None; tool=None
    try:
        group=Path(tempfile.mkdtemp(prefix='oeagent-test-',dir=CGROOT));tool=EgressTool(group,a.helper); before=tool.total()
        sender='''import os,socket,sys
from pathlib import Path
(Path(sys.argv[1])/"cgroup.procs").write_text(str(os.getpid()))
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as recv,socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as send:
 recv.bind(("127.0.0.1",0)); recv.settimeout(2)
 for _ in range(16): send.sendto(b"a"*256,recv.getsockname()); recv.recvfrom(512)
'''
        subprocess.run([sys.executable,'-c',sender,str(group)],check=True,timeout=5); after=tool.total()
        if after-before<4096: raise AssertionError('no matching traffic counted')
        print(json.dumps({'real_hook':'cgroup_skb/egress','scope':'isolated-test-cgroup','payload_bytes':4096,'observed_bytes':after-before})); return 0
    except (PermissionError,OSError,RuntimeError) as e: print('UNAVAILABLE:',e,file=sys.stderr);return 77
    finally:
        if tool:tool.close()
        if group:group.rmdir()
if __name__=='__main__':sys.exit(main())
