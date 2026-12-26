"""Repeat the same HTTP schedules without the controller or any sched_ext policy."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd() / 'experiments'))
from http_learning import Publisher, plan, run_service, sequence, workload_group


def main():
    previous = json.loads(Path('results/complete.json').read_text())
    root = Path('native').resolve()
    root.mkdir()
    initial = sequence()
    for seed in range(previous['seed'], previous['seed'] + previous['pairs']):
        folder = root / str(seed)
        folder.mkdir()
        args = argparse.Namespace(out=folder, cpu=0, client_cpu=2, workers=2, seconds=6, warmup=1,
                                  rate=3500, sample_hz=5, proxy_us=None, backlog=None, seed=seed,
                                  episodes=plan(2, 4000, 20, seed)[1:])
        with workload_group(True) as group:
            info = dict(args=vars(args), cgroup_inode=group.stat().st_ino, start=sequence())
            (folder / 'environment.json').write_text(json.dumps(info, default=str))
            publisher = Publisher(args, group)
            result = run_service(args, [0], group, False, folder / 'windows.jsonl',
                                 publisher.publish, publisher, 'http')
        result.update(restored=True, end=sequence())
        if result['end'] != initial:
            raise RuntimeError('unexpected scheduler activation')
        (folder / 'complete.json').write_text(json.dumps(result))
        print(seed, round(result['p99_ms'], 3), round(result['blocks_per_s']), flush=True)
    (root / 'complete.json').write_text(json.dumps(dict(initial=initial, final=sequence())))


if __name__ == '__main__':
    main()
