"""Compare CLI peak RSS after ready on an empty, temporary cgroup."""
import json
from pathlib import Path
import random
import sys
import time

sys.path.insert(0, str(Path('experiments').resolve()))
from benchmark import workload_group
from paired import accounting
import subprocess

rng = random.Random(22701)
with workload_group(True) as group:
    cmd = [sys.executable, '-B', '-m', 'oeagent', 'run', '--offline', '--backend', 'dry-run',
           '--cgroup', str(group), '--cpus', '0,1', '--sampling', 'adaptive', '--interval', '.1', '--samples', '3']
    for index in range(5):
        for version in rng.sample(['validation', 'confirm'], 2):
            with subprocess.Popen(cmd, cwd=Path('..') / version, stdout=subprocess.PIPE, text=True) as p:
                ready = json.loads(p.stdout.readline())
                sample = json.loads(p.stdout.readline())
                usage = accounting(p)
                rest, _ = p.communicate(timeout=5)
                if p.returncode or ready['event'] != 'ready' or sample['event'] != 'sample':
                    raise RuntimeError('agent failed')
                print(json.dumps(dict(index=index, version=version, usage=usage, cmd=cmd)), flush=True)
