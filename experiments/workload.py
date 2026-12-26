"""以定长数据块计算和周期定时器产生可复现的本地负载，吞吐按每秒完成的块数统计。"""
import argparse, hashlib, json, math, multiprocessing as mp, os, statistics, time

def worker(mode, start, cpu, seconds, out, group, partial):
    if group:
        (group / 'cgroup.procs').write_text(str(os.getpid()))
    if partial:
        from oeagent.scx import join_partial
        join_partial()
    os.sched_setaffinity(0,{cpu}); start.wait(5); begin=time.monotonic(); end=begin+seconds
    if mode=='compute':
        count=0; data=b'X'*65536
        while time.monotonic()<end:
            hashlib.sha256(data).digest(); count+=1
        out.put((mode,count/(time.monotonic()-begin)))
    else:
        period=.005; deadline=begin+period; lateness=[]
        while deadline<=end:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            now = time.monotonic()
            # 在实际醒来时一次结算全部错过的节拍。
            # 逐次让出 CPU 会把一次停顿扩大成多次延迟。
            while deadline <= min(now, end):
                lateness.append((now - deadline) * 1000)
                deadline += period
        out.put((mode,lateness))

# 探针测唤醒延迟，后台吞吐按每秒完成的块数统计。
def run_load(cpus,seconds,nworkers,scenario,group=None,partial=False):
    if seconds<.1 or seconds>600 or nworkers<1 or nworkers>64: raise ValueError('invalid load parameters')
    ctx=mp.get_context('fork'); start=ctx.Event(); q=ctx.Queue(); jobs=[]; rows=[]
    for i in range(nworkers+(scenario=='mixed')):
        mode='timer' if i==nworkers else 'compute'; p=ctx.Process(target=worker,args=(mode,start,cpus[i%len(cpus)],seconds,q,group,partial)); jobs.append(p)
    try:
        for p in jobs: p.start()
        if group:
            deadline = time.monotonic() + 3
            while set(map(int, (group/'cgroup.procs').read_text().split())) != {p.pid for p in jobs}:
                if time.monotonic() > deadline or any(not p.is_alive() for p in jobs):
                    raise RuntimeError('workload did not join its cgroup')
                time.sleep(.01)
        start.set(); end=time.monotonic()+seconds+10
        observed_ops = set()
        if group:
            from oeagent.linux import SCX
            from oeagent.scx import task_enabled
            # 逐个核验工作线程的调度状态。
            while all(p.is_alive() for p in jobs) and time.monotonic() < end - 10:
                try:
                    enabled = [task_enabled(p.pid) for p in jobs]
                    if not partial and any(enabled):
                        raise RuntimeError('unexpected sched_ext worker in default arm')
                    if all(enabled):
                        ops = (SCX / 'root/ops').read_text().strip()
                        if ops:
                            observed_ops.add(ops)
                except (FileNotFoundError, ProcessLookupError):
                    pass  # 读取快照期间控制器可能卸载调度器。
                time.sleep(.05)
        for _ in jobs: rows.append(q.get(timeout=max(.1,end-time.monotonic())))
        for p in jobs:
            p.join(1)
            if p.exitcode!=0: raise RuntimeError('load worker failed')
    finally:
        for p in jobs:
            if p.pid and p.is_alive(): p.terminate(); p.join()
        q.close(); q.join_thread()
    ticks=sorted(t for mode,values in rows if mode=='timer' for t in values)
    metrics = {'blocks_per_s':sum(v for k,v in rows if k=='compute'),'p99_ms':ticks[math.ceil(.99*len(ticks))-1] if ticks else None,'timer_samples':len(ticks)}

    if group:
        metrics['worker_ops'] = ','.join(sorted(observed_ops))
    return metrics
