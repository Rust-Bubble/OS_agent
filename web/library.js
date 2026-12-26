import { icon } from './icons.js';
import { escape as esc, fmt, median, policies } from './data.js';

const source = 'evidence/ubuntu-7.0-stage3b/v2/results/';
const recordLabel = {
  explore: '自主试探',
  reuse: '复用后复验',
  skip: '跳过相似试探',
  local_skip: '本轮跳过',
  budget: '试探额度用完',
  discard: '证据中断',
  record: '记录结果',
};
const json = (value) => `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
const title = (run) => (run.objective === 'progress' ? 'HTTP 吞吐目标' : 'HTTP 严格延迟目标');
const plan = (run) => `P99 ≤ ${fmt(run.target, 1)} ms · 进度 ≥ ${fmt(run.floor, 0)} 块/s`;
// 发起试探、跳过试探和记录验证结果是不同事件；不能仅凭开始事件就显示试探成功。
function summarize(run) {
  const decisions = run.events.map(([, event]) => event.learning).filter(Boolean);
  const start = decisions.find((d) => d.started);
  const recorded = decisions.find((d) => d.mode === 'record');
  const skip = decisions.find((d) => ['skip', 'local_skip'].includes(d.mode));
  const choice = start || skip;
  const result = recorded
    ? recorded.gain
      ? '试探有效'
      : '回滚至先前策略'
    : skip
      ? '避免重复试探'
      : '无新增经验';
  return { choice, recorded, result, skip };
}
export function libraryView(archive) {
  const library = archive.library || { runs: [], issues: [] };
  const rows = library.runs.map(summarize);
  const good = rows.filter((row) => row.recorded?.gain).length;
  const bad = rows.filter((row) => row.recorded?.gain === false).length;
  const reuse = rows.filter((row) => row.choice?.mode === 'reuse').length;
  const skipped = rows.filter((row) => row.skip?.mode === 'skip').length;
  const stats = [
    ['有效试探', good, 'CircleCheck', 'latency'],
    ['失败回滚', bad, 'Undo2', 'warn'],
    ['复用后复验', reuse, 'RotateCw', 'default'],
    ['跨轮跳过', skipped, 'ShieldCheck', 'throughput'],
  ];
  const cards = stats
    .map(
      ([label, value, symbol, tone]) =>
        `<div class="panel metric ${tone}"><div class="caption"><span class="ico">${icon(symbol, 17)}</span>${label}</div><div class="value">${value}<small>轮</small></div></div>`,
    )
    .join('');
  const studies = library.runs
    .map((run, i) => {
      const { choice, recorded, result } = rows[i];
      const matches = choice ? `${choice.gains} 成功 / ${choice.matches} 匹配` : '—';
      const tone = recorded?.gain ? 'good' : recorded ? 'bad' : '';
      return `<tr><td><b>${title(run)}</b><small class="study-plan">${plan(run)}</small></td><td>第 ${run.round} 轮</td>
      <td>${esc(matches)}</td><td>${recordLabel[choice?.mode] || '沿用当前策略'}</td><td class="${tone}">${result}</td>
      <td><button class="link" data-do="study-${i}">查看过程 ${icon('ChevronRight', 14)}</button></td></tr>`;
    })
    .join('');
  const benchmark = archive.batches.confirm.prior?.pairs;
  return `${library.issues.length ? `<p class="notice">${esc(library.issues.join(' · '))}</p>` : ''}
    ${
      studies
        ? `<div class="metrics">${cards}</div><section class="panel results studies">
      <div class="card-head"><h2>${icon('BookOpen')}HTTP 吞吐策略试探</h2><small>按应用目标独立匹配 · 同一轮可复用并记录结果</small></div>
      <div class="scroll"><table><thead><tr><th>场景</th><th>运行</th><th>历史经验</th><th>决策</th><th>验证结果</th><th>详情</th></tr></thead><tbody>${studies}</tbody></table></div></section>`
        : '<div class="panel empty">未导入应用学习记录</div>'
    }
    ${
      benchmark
        ? `<section class="panel results"><div class="card-head"><h2>${icon('Layers')}负载策略经验</h2><button class="link" data-do="benchmark">查看配对依据 ${icon('ArrowRight', 15)}</button></div>
      <div class="inline memory-kinds">${Object.entries(benchmark)
        .map(([kind, items]) => `<span>${esc(kind)} · ${items.length} 轮配对</span>`)
        .join('')}</div></section>`
        : ''
    }`;
}
export function studyDetail(library, index) {
  const run = library.runs[index];
  if (!run) return '';
  const { choice, result, skip } = summarize(run);
  const events = run.events.filter(
    ([, e]) =>
      e.learning?.started ||
      e.learning?.mode === 'record' ||
      (choice && e.learning === choice) ||
      (skip && e.learning === skip) ||
      e.rollback,
  );
  const links = (label, indexes) =>
    indexes.length
      ? `<h3>${label}</h3><div class="memory-kinds inline">${indexes.map((i) => `<button class="link" data-do="study-${i}">第 ${library.runs[i].round} 轮 · ${summarize(library.runs[i]).result} ${icon('ArrowRight', 14)}</button>`).join('')}</div>`
      : '';
  const following = library.runs.flatMap((item, i) => (item.sources?.includes(index) ? [i] : []));
  const sequence = events
    .map(([line, event]) => {
      const step = event.learning;
      const description = step?.mode === 'record' ? result : recordLabel[step?.mode] || '回滚';
      return `<div class="trial"><b>采样 #${esc(event.index)}　${description}</b>
        <p>${policies[event.before]} → ${policies[event.active]} · 内核回读 ${esc(event.kernel_ops || 'Linux 默认')}</p>
        ${step?.matches != null ? `<p>匹配 ${esc(step.matches)} 条，其中 ${esc(step.gains)} 条有效，置信度 ${fmt(step.confidence * 100, 1)}%</p>` : ''}
        ${event.measured ? `<p>报告所属策略 · ${policies[event.measured.policy]}<br>应用 P99 ${fmt(event.measured.p99_ms, 3)} ms · 进度 ${fmt(event.measured.progress_per_s, 1)} 块/s</p>` : ''}
        <details><summary>原始记录 · 第 ${line} 行</summary>${json(event)}</details></div>`;
    })
    .join('');
  return `<h3>${title(run)}</h3><p>${plan(run)}</p>${sequence || '<p>本轮未触发经验试探或跳过判定。</p>'}
    ${links('本次匹配的经验来源', run.sources || [])}${links('后续匹配这条经验的运行', following)}
    <h3>数据来源</h3><p>Linux ${esc(library.kernel)}</p><p>${source}${esc(run.name)}/agent.jsonl</p><p>使用同轮经验快照与记录时间核对来源。</p>`;
}
export function priorDetail(batch, key) {
  const prior = batch.prior;
  if (!prior?.pairs) return '<p>本次运行未提供经验快照。</p>';
  const details = Object.entries(prior.pairs)
    .map(([kind, items]) => {
      const rows = ['default', 'latency', 'throughput']
        .map((policy) => {
          const rate = median(items.map((pair) => pair[policy]?.blocks_per_s));
          const p99 = median(items.map((pair) => pair[policy]?.p99_ms));
          return `<tr><td>${policies[policy]}</td><td>${fmt(rate, 1)}</td><td>${p99 === null ? '—' : fmt(p99, 3)}</td></tr>`;
        })
        .join('');
      return `<h3>${esc(kind)} · ${items.length} 轮配对</h3><table><thead><tr><th>策略</th><th>吞吐 (块/s)</th><th>P99 (ms)</th></tr></thead><tbody>${rows}</tbody></table>`;
    })
    .join('');
  return `<p>每种策略取各轮中位数。纯计算负载仅比较吞吐。</p>${details}
    <p>evidence/ubuntu-7.0-stage2/${esc(key)}/results/prior.json</p><details><summary>环境与原始配对</summary>${json(prior)}</details>`;
}
