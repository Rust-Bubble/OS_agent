"""Build a static, read-only replay bundle from the Stage 2 archive."""
import argparse
import json
import math
import re
import zipfile
from pathlib import Path

WEB = Path(__file__).resolve().parent
DEFAULT = WEB.parent / 'evidence' / 'ubuntu-7.0-stage2'
PHASES = ('confirm', 'validation', 'pilot')
CASES = ('resume', 'interrupt', 'unmet', 'full', 'observe', 'system')


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


class Archive:
    def __init__(self, folder, root):
        self.folder = folder
        self.root = root
        self.issues = []

    def issue(self, name, message):
        self.issues.append(f'{self.folder.relative_to(self.root).as_posix()}/{name} · {message}')

    def read(self, name, lines=False):
        path = self.folder / name
        try:
            if not path.resolve().is_relative_to(self.root) or path.suffix not in ('.json', '.jsonl'):
                raise ValueError('路径超出归档')
            text = path.read_text(encoding='utf-8-sig')
        except (ValueError, OSError):
            self.issue(name, '文件缺失或无法读取')
            return [] if lines else {}
        records = []
        for number, line in enumerate(text.splitlines() if lines else [text], 1):
            try:
                row = json.loads(line, parse_constant=lambda token: None)
                if not isinstance(row, dict):
                    raise ValueError
                if not lines:
                    return row
                if row.get('event') == 'sample':
                    if not finite(row.get('t', row.get('index'))) or not isinstance(row.get('sample'), dict):
                        raise ValueError
                    if not all(finite(row['sample'].get(k)) for k in ('busy', 'pressure')):
                        self.issue(name, f'第 {number} 行缺少 CPU 指标')
                records.append([number, row])
            except ValueError as error:
                self.issue(name, f'第 {number if lines else getattr(error, "lineno", 1)} 行记录损坏')
        return records if lines else {}

    # 读取并检查归档事件边界，保留数据问题供回放展示，避免把残缺记录当成完整试验。
    def events(self, name, target=False):
        rows = self.read(name, lines=True)
        start, stop = ('plan', 'result') if target else ('ready', 'interrupted')
        if not rows or rows[0][1].get('event') != start or rows[-1][1].get('event') != stop:
            self.issue(name, '缺少开始或结束记录')
        if not any(row.get('event') == 'sample' for _, row in rows):
            self.issue(name, '暂无采样数据')
        return rows

    def measurement(self, name, arm, case):
        data = self.read(name)
        values = {}
        if not data:
            return values
        if data.get('case') != case or data.get('arm') != arm:
            self.issue(name, '方案或负载与计划不符')
            return values
        workers, seconds, period, delay = case
        rows = data.get('rows') or []
        blocks = [r['blocks'] for r in rows if isinstance(r, dict) and finite(r.get('blocks'))]
        if len(blocks) == workers:
            values['rate'] = sum(blocks) / seconds
        else:
            self.issue(name, '计算进程计数缺失')
        if period:
            wakes = next((r['wakes'] for r in rows if isinstance(r, dict) and 'wakes' in r), None)
            if (isinstance(wakes, list) and wakes and all(map(finite, wakes))
                    and len(wakes) == (seconds * 1000 - delay) // period):
                ticks = [(t - (delay + i * period) * 10**6) / 1e6 for i, t in enumerate(wakes, 1)]
                values['ticks'] = len(ticks)
                values['p99'] = sorted(ticks)[math.ceil(.99 * len(ticks)) - 1]
            else:
                self.issue(name, '定时器唤醒记录缺失或数量异常')
        if arm != 'native':
            a, b = data.get('before'), data.get('after')
            try:
                elapsed = b['at'] - a['at']
                if elapsed <= 0:
                    raise ValueError
                values['cpu'] = 100 * (b['cpu_ns'] - a['cpu_ns']) / elapsed
                values['peak'] = b['peak_kib'] / 1024
            except (TypeError, KeyError, ValueError):
                self.issue(name, 'Agent 进程开销记录不完整')
        trace = data.get('trace') or []
        values['trace'] = [t for t in trace if isinstance(t, list) and len(t) == 3
                           and finite(t[0]) and finite(t[1]) and isinstance(t[2], str)]
        if not values['trace'] or len(values['trace']) != len(trace):
            self.issue(name, '线程回读缺失或损坏')
        seq = data.get('seq')
        if isinstance(seq, list) and len(seq) == 2 and all(map(finite, seq)):
            values['seq'] = seq
        else:
            self.issue(name, '缺少加载序号')
        values['raw'] = data
        return values

    def batch(self):
        plan = self.read('plan.json')
        complete = self.read('complete.json')
        order = plan.get('order') or []
        runs = {}
        if not order or not isinstance(order, list):
            self.issue('plan.json', '缺少运行顺序')
            order = []
        for pos, item in enumerate(order, 1):
            try:
                name, arm, case = item
                if (not re.fullmatch(r'\d+-\d+-[a-z]+', name) or name.split('-')[2] != arm
                        or name in runs or len(case) != 4 or not all(map(finite, case))
                        or min(case) < 0 or case[1] == 0):
                    raise ValueError
            except (TypeError, ValueError):
                self.issue('plan.json', f'第 {pos} 项运行无效')
                continue
            metrics = self.measurement(name + '.json', arm, case)
            events = [] if arm == 'native' else self.events(name + '.jsonl')
            runs[name] = dict(arm=arm, case=case, events=events, **metrics)
        if complete.get('count') != len(order):
            self.issue('complete.json', f'完成数与计划的 {len(order)} 组不一致')
        prior = self.read('prior.json') if (self.folder / 'prior.json').is_file() else None
        return dict(plan=plan, complete=complete, runs=runs, prior=prior, issues=self.issues)

    def goal(self):
        events = self.events('agent.jsonl', target=True)
        reports = self.read('reports.jsonl', lines=True)
        plan = next((e for _, e in events if e.get('event') == 'plan'), {})
        if sum(e.get('event') == 'sample' for _, e in events) != plan.get('samples'):
            self.issue('agent.jsonl', '采样数与计划不一致')
        return dict(events=events, reports=reports, issues=self.issues)


# 将试探决策关联到实际验证其结果的样本，而不是把发起试探当成已获得收益。
def learning_archive(folder):
    """Link HTTP trial decisions to the samples where the Agent verified the result."""
    archive = Archive(folder, folder)
    complete = archive.read('complete.json')
    runs = []
    seed, count = complete.get('seed'), complete.get('pairs')
    if not isinstance(seed, int) or not isinstance(count, int) or not 0 < count <= 100:
        archive.issue('complete.json', '缺少有效的配对数量或种子')
        return dict(runs=[], issues=archive.issues)
    for objective in ('progress', 'latency'):
        owners = {}
        for number in range(seed, seed + count):
            name = f'{objective}-{number}-learn'
            source = Archive(folder / name, folder)
            records = source.events('agent.jsonl', target=True)
            prior = source.read('prior.json').get('records', []) if (source.folder / 'prior.json').is_file() else []
            history = source.read('history.json').get('records', [])
            archive.issues.extend(source.issues)
            if not records:
                continue
            plan = records[0][1]
            events = []
            for line, event in records:
                decision = event.get('learning') or {}
                if decision or event.get('rollback'):
                    if 'at_ns' in decision:
                        decision['at_ns'] = str(decision['at_ns'])
                    events.append([line, event])
            # Only attribute individual matches when every prior record was used.
            decision = next((event['learning'] for _, event in events if event.get('learning', {}).get('started')
                             or event.get('learning', {}).get('mode') == 'skip'), {})
            sources = []
            if len(prior) == decision.get('matches') and all(isinstance(row, dict) for row in prior):
                for row in prior:
                    owner = owners.get((row.get('scope'), row.get('at_ns')))
                    if owner is not None:
                        sources.append(owner)
            if any(event.get('learning', {}).get('mode') == 'record' for _, event in events):
                for row in history:
                    if isinstance(row, dict) and row not in prior and row.get('at_ns'):
                        owners[(row.get('scope'), row['at_ns'])] = len(runs)
            runs.append(dict(name=name, objective=objective, target=plan.get('target_ms'),
                             floor=plan.get('min_progress'), events=events, sources=sources,
                             round=number-seed+1))
    return dict(runs=runs, kernel=complete.get('kernel'), issues=archive.issues)


def build(root, output, learning=None):
    root = root.resolve()
    batches = {p: Archive(root / p / 'results', root).batch() for p in PHASES}
    goals = {g: Archive(root / 'confirm/recheck' / g, root).goal() for g in CASES}
    for name, group in {**batches, **goals}.items():
        print(name, len(group.get('runs', group.get('events', []))), 'records,', len(group['issues']), 'issues')
        for issue in group['issues']:
            print(issue)
    library = learning_archive(learning.resolve()) if learning else dict(runs=[], issues=[])
    print('learning', len(library['runs']), 'runs,', len(library['issues']), 'issues')
    for issue in library['issues']:
        print(issue)
    encoded = json.dumps(dict(batches=batches, goals=goals, library=library), ensure_ascii=False,
                         separators=(',', ':'), allow_nan=False)
    output.mkdir(exist_ok=True, parents=True)
    staging = output / 'archive.json.tmp'
    staging.write_text(encoded, encoding='utf-8')
    staging.replace(output / 'archive.json')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=DEFAULT)
    parser.add_argument('--output', type=Path, default=WEB / 'data')
    parser.add_argument('--zip', type=Path, help='Package the site and documentation for offline use')
    parser.add_argument('--learning', type=Path, help='Stage 3B v2/results directory')
    args = parser.parse_args()
    learning = args.learning
    if learning is None and args.source.resolve() == DEFAULT.resolve():
        learning = DEFAULT.parent / 'ubuntu-7.0-stage3b/v2/results'
    build(args.source, args.output, learning)
    if args.zip:
        with zipfile.ZipFile(args.zip, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for file in ['index.html', 'style.css', 'app.js', 'data.js', 'chart.js', 'icons.js',
                         'live.js', 'library.js', 'screenshots/overview.png', 'screenshots/library.png',
                         'LICENSE-lucide.txt', 'README.md', 'build.py', 'serve.py', 'probe.py', 'logo.png',
                         'screenshots/decision.png', 'screenshots/comparison.png', 'screenshots/recovery.png']:
                bundle.write(WEB / file, 'web/' + file)
            bundle.write(args.output / 'archive.json', 'web/data/archive.json')
