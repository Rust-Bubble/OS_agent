export const goals = {
  resume: '应用反馈中断与恢复',
  interrupt: '持续缺少应用报告',
  unmet: '目标未达',
  full: '完整反馈',
  observe: '只读观测',
  system: '仅系统指标',
};
export const arms = {
  native: 'Linux 原生',
  throughput: '固定吞吐',
  latency: '固定延迟',
  rules: '原规则',
  memory: '原规则＋经验',
  lean: '经验＋快照复用',
  adaptive: '自适应调度',
};
export const policies = {
  default: '默认调度',
  latency: '延迟优先',
  throughput: '吞吐优先',
  observed: '只读观测',
};
export const actions = {
  hold: '保持',
  debounce: '等待连续投票',
  cooldown: '冷却中',
  observe: '只读观测',
  switch: '切换',
};
export const origins = {
  thread_wake: '线程唤醒识别',
  experience: '历史经验',
  learning: '试探经验',
  rules_uncertain: '经验不足，使用实时规则',
  fixed: '固定方案',
  rules: '实时规则',
  recovery: '中断保护',
  application: '应用反馈',
};
export const status = { unknown: '证据不足', missed: '未达标', met: '已达标' };
export const colors = {
  default: '#3868eb',
  latency: '#00a596',
  throughput: '#8855e9',
  observed: '#748396',
  warn: '#ed8c29',
};
export const fmt = (value, digits = 2) =>
  Number.isFinite(value)
    ? value.toLocaleString('en-US', {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      })
    : '暂无数据';
export const pct = (value) =>
  Number.isFinite(value) ? (value > 0 ? '+' : '') + fmt(value) + '%' : '无法配对';
export const escape = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
export const pathBase = 'evidence/ubuntu-7.0-stage2/';

const explanations = {
  'no qualifying contention or saturation': '当前负载较轻，维持默认调度',
  'sustained CPU demand': 'CPU 需求持续较高，优先保障计算吞吐',
  'cpu contention and late wakeup or active egress': 'CPU 争用伴随唤醒延迟或出站流量，优先降低延迟',
  'trial: application progress below floor': '应用进度低于目标，试探吞吐优先策略',
  'rollback: latency or progress objective missed': '延迟或进度未达标，恢复先前策略',
  'rollback: application observations interrupted': '应用报告中断，恢复先前策略',
  'comparable trials failed': '相似试探曾失败，跳过本次试探',
  'revalidate gains from comparable trials': '复用历史有效策略，重新验证收益',
  'skip previously unsuccessful progress trial': '跳过此前失败的进度试探',
  'skip comparable failed progress trial': '避免重复相似的失败试探',
  'skip trial: comparable runs exceeded latency target': '相似试探曾导致延迟超标，本次跳过',
  'await reliable application windows after interruption': '等待重新收齐有效观测窗口',
  'keep measured application policy': '保持当前策略，持续检查应用反馈',
  'application P99 missed with CPU queueing': '应用 P99 超标，CPU 队列存在等待',
  'application late without CPU queueing': '应用延迟超标，未观察到 CPU 排队',
  'await another application window': '等待下一个应用反馈窗口',
  'ignore window spanning policy switch': '跳过跨越策略切换的反馈窗口',
  'confirm progress gain in another window': '等待下一窗口确认进度改善',
  'verified progress gain within latency target': '延迟满足目标，已确认进度改善',
  'fixed experiment arm': '按配置保持固定策略',
  'exploration budget exhausted': '本轮试探额度已用完',
};
export function explain(event) {
  return escape(explanations[event.reason] || event.reason || '暂无决策依据');
}

function indexRun(run, goal) {
  const records = run.events.map(([line, raw]) => ({ ...raw, line, raw }));
  run.start = records.find((e) => ['ready', 'plan'].includes(e.event));
  run.result = records.find((e) => e.event === 'result');
  run.samples = records.filter((e) => e.event === 'sample');
  run.byIndex =
    goal && (!run.result?.started_ns || run.samples.some((e) => !Number.isFinite(e.verified_ns)));
  if (goal) {
    run.samples.sort((a, b) => a.index - b.index);
    for (const e of run.samples) {
      e.t = run.byIndex ? e.index : (e.verified_ns - run.result.started_ns) / 1e9;
    }
  }
  run.groups = [];
  for (const [i, e] of run.samples.entries()) {
    const last = run.groups.at(-1);
    const previous = run.samples[i - 1];
    e.resumed = previous?.stage === 'recovering' && e.stage === 'tracking';
    const repeated =
      last &&
      ['hold', 'observe'].includes(e.action) &&
      previous.line + 1 === e.line &&
      ['action', 'desired', 'active', 'decision_source', 'stage'].every((k) => e[k] === previous[k]);
    if (repeated) last.end = i;
    else run.groups.push({ first: i, end: i });
  }
  run.switches = run.samples.filter((e) => e.action === 'switch');
  run.duration = run.samples.at(-1)?.t ?? run.case?.[1] ?? 0;
  run.initial = goal ? run.duration : (run.switches[0]?.t ?? run.samples[0]?.t ?? 0);
  return run;
}

export async function loadArchive() {
  const response = await fetch('./data/archive.json', { cache: 'no-store' });
  if (!response.ok) throw Error('data/archive.json 加载失败');
  const data = await response.json();
  for (const batch of Object.values(data.batches)) {
    batch.scenes = {};
    for (const [name, run] of Object.entries(batch.runs)) {
      const [round, scene] = name.split('-');
      const group = (batch.scenes[scene] ??= { workload: run.case, rounds: {}, arms: [] });
      const row = (group.rounds[round] ??= {});
      if (!group.arms.includes(run.arm)) group.arms.push(run.arm);
      run.name = name;
      row[run.arm] = indexRun(run, false);
    }
    for (const scene of Object.values(batch.scenes)) {
      scene.arms = Object.keys(arms).filter((arm) => scene.arms.includes(arm));
    }
    const args = Array.isArray(batch.plan.argv) ? batch.plan.argv : [];
    batch.seed = args.includes('--seed') ? args[args.indexOf('--seed') + 1] : null;
    batch.system =
      String(batch.plan.host?.os_release || '').match(/PRETTY_NAME="([^"]+)"/)?.[1] || '系统未记录';
  }
  for (const [name, run] of Object.entries(data.goals)) {
    run.name = name;
    indexRun(run, true);
  }
  return data;
}

export function median(nums) {
  const a = nums.filter(Number.isFinite).sort((a, b) => a - b);
  if (!a.length) return null;
  return (a[Math.floor((a.length - 1) / 2)] + a[Math.floor(a.length / 2)]) / 2;
}

// 返回相对基线的改善百分比：延迟下降、吞吐上升均为正。基线为零时返回 null 而非零收益。
export function change(run, ref, key) {
  if (!Number.isFinite(run?.[key]) || !Number.isFinite(ref?.[key]) || !ref[key]) return null;
  return 100 * (run[key] / ref[key] - 1) * (key === 'p99' ? -1 : 1);
}

export function compare(rows, arm, base) {
  const diffs = rows.map((row) => ({
    latency: change(row[arm], row[base], 'p99'),
    rate: change(row[arm], row[base], 'rate'),
  }));
  const valid = diffs.filter((d) => Number.isFinite(d.latency) && Number.isFinite(d.rate));
  const summarize = (key) => {
    const nums = diffs.map((d) => d[key]).filter(Number.isFinite);
    return {
      count: nums.length,
      wins: nums.filter((v) => v > 0).length,
      median: median(nums),
      min: nums.length ? Math.min(...nums) : null,
      max: nums.length ? Math.max(...nums) : null,
    };
  };
  return {
    latency: summarize('latency'),
    rate: summarize('rate'),
    pairs: valid.length,
    passed: valid.filter((d) => d.latency >= 10 && d.rate >= -3).length,
  };
}
