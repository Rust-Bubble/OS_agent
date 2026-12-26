"""SP3 acceptance in a dedicated VM, not a package installer. Default: checks only.
With --execute, actual attach and detach each configured foreground scheduler, then
run the four-arm benchmark. Never stops another program's scheduler.
"""
import argparse, hashlib, json, os, shutil, subprocess, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from oeagent.linux import doctor
from oeagent.scx import load_config

# 默认只检查环境；显式执行模式才实际挂载、卸载并跑对照实验，应在专用虚拟机中使用。
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--execute', action='store_true')
    p.add_argument('--config', type=Path, default=ROOT / 'configs/agent.json')
    p.add_argument('--out', type=Path)
    p.add_argument('--seconds', type=float, default=12)
    p.add_argument('--repeat', type=int, default=5)
    p.add_argument('--cpus')
    p.add_argument('--functional-only', action='store_true',
                   help='verify real scheduling under emulation without claiming performance results')
    a = p.parse_args()
    cfg=a.config.resolve(strict=True); config=load_config(cfg);info=doctor(); checks={}; signatures={}
    checks['openEuler_24.03_SP3']='openeuler' in (info['os_release'] or '').lower() and '24.03' in info['os_release'] and 'SP3' in info['os_release'].upper()
    checks['kernel_scx_idle']=info['sched_ext_state']=='disabled';checks['btf']=info['btf'];checks['psi']=info['psi'];checks['root_for_acceptance']=os.geteuid()==0
    info['container_marker'] = Path('/.dockerenv').exists() or Path('/run/.containerenv').exists()
    checks['outside_container'] = not info['container_marker']
    for label in ('throughput','latency'):
        profile = config['profiles'][label]
        exe = shutil.which(profile['argv'][0])
        checks['executable_'+label] = bool(exe)
        if exe:
            signatures[label] = {'path': exe, 'sha256': hashlib.sha256(Path(exe).read_bytes()).hexdigest()}
            if Path(exe).name == 'oe-scx' and profile.get('scope') == 'partial':
                obj = Path(exe).resolve().with_name('oe_' + label + '.bpf.o')
                checks['object_'+label] = obj.is_file()
                if obj.is_file():
                    signatures[label]['bpf_sha256'] = hashlib.sha256(obj.read_bytes()).hexdigest()
    result={'checks':checks,'environment':info,'executables':signatures,'functional_only':a.functional_only}; print(json.dumps(result,indent=2),flush=True)
    if not all(checks.values()): print('NOT READY: no scheduler changes made',file=sys.stderr);return 2
    if not a.execute: return 0
    if not a.out or a.out.exists(): p.error('--execute requires --out pointing to a NEW directory')
    if not (.2<=a.seconds<=120 and 1<=a.repeat<=50):p.error('invalid benchmark range')
    a.out.mkdir(parents=True);(a.out/'preflight.json').write_text(json.dumps(result,indent=2))
    for label in ('throughput','latency'):
        with (a.out/(label+'.jsonl')).open('x') as out,(a.out/(label+'.stderr')).open('x') as err:
            subprocess.run([sys.executable,'-m','oeagent','run','--offline','--backend','scx','--config',str(cfg),'--fixed',label,'--samples','3','--interval','.25'],cwd=ROOT,stdout=out,stderr=err,check=True)
        if doctor()['sched_ext_state']!='disabled':raise RuntimeError('scheduler was not released')
    cmd=[sys.executable,str(ROOT/'experiments/benchmark.py'),'--backend','scx','--out',str(a.out/'comparison'),'--config',str(cfg),'--seconds',str(a.seconds),'--repeat',str(a.repeat)]
    if a.functional_only:
        cmd.append('--functional-only')
    if a.cpus:cmd+=['--cpus',a.cpus]
    subprocess.run(cmd,check=True);return 0
if __name__=='__main__':sys.exit(main())
