"""One bounded, real workload: hashing, OCR-like periodic compute bursts, then idle."""
import hashlib
import os
from pathlib import Path
import sys
import time
from .linux import group_path

# 此进程产生有时限的实验负载；计算突发和空闲阶段用于观察控制器如何响应负载变化。
def main():
    group=group_path(sys.argv[1]); kind=sys.argv[2]
    if not group.name.startswith('oeagent-job-') or kind not in ('cpu','latency','mixed'):return 2
    (group/'cgroup.procs').write_text(str(os.getpid()))
    if sys.argv[3:] == ['--partial']:
        from .scx import join_partial
        join_partial()
    print('ready',flush=True);start=time.monotonic();block=b'a'*8192
    while True:
        elapsed=time.monotonic()-start
        if elapsed>=9:return 0
        phase=kind if kind!='mixed' else ('cpu' if elapsed<2.4 else 'latency' if elapsed<4.9 else 'idle')
        if phase=='idle':time.sleep(.05);continue
        until=time.monotonic()+(.025 if phase=='cpu' else .0017)
        while time.monotonic()<until:hashlib.sha256(block).digest()
        if phase=='latency':time.sleep(.008)
if __name__=='__main__':sys.exit(main())
