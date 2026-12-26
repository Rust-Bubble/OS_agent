import { icon } from './icons.js';
import { escape as esc, fmt, origins, policies, actions, explain as reason } from './data.js';
import { LIVE_TICK_MS, resourcePlot, windowPlot } from './chart.js';

const $ = (key) => document.querySelector(key);
const percent = (v) => (Number.isFinite(v) ? fmt(v, 1) + '%' : '—');
const clock = (t) => new Date(t).toLocaleTimeString('zh-CN', { hour12: false });
const policy = (key) => (Object.hasOwn(policies, key) ? policies[key] : '待确认');
const button = (action, label, symbol = 'ChevronRight') =>
  `<button class="link" data-do="${action}">${label} ${icon(symbol, 15)}</button>`;
let minutes = 1;
let detail = false;
let pinnedEnd = null;
function scheduler(h) {
  if (h.state === 'disabled') return 'Linux 默认';
  if (h.ops === 'oe_latency') return '延迟优先';
  if (h.ops === 'oe_throughput') return '吞吐优先';
  return esc(h.ops || h.state || '暂不可用');
}
function processLabel(agent) {
  if (!agent || agent.read_error) return 'Agent 状态获取失败';
  if (!agent.processes.length) return agent.consoles ? 'Agent 交互终端已开启' : 'Agent 未运行';
  if (agent.processes.length > 1) return agent.processes.length + ' 个资源管控任务';
  if (agent.age > 30) return 'Agent 采样延迟';
  return agent.processes[0].mode === 'observe' ? 'Agent 只读观测' : 'Agent 运行中';
}
function eventLabel(event) {
  if (event.backend === 'dry-run') return '建议' + policy(event.desired);
  if (event.rollback) return '回滚至' + policy(event.active);
  if (event.learning?.mode === 'record') return event.learning.gain ? '记录有效试探' : '记录试探失败';
  if (event.learning?.mode === 'reuse') return event.learning.started ? '复用后复验' : '匹配经验，等待确认';
  if (['skip', 'local_skip'].includes(event.learning?.mode)) return '跳过相似试探';
  if (event.action === 'switch') return policy(event.before) + ' → ' + policy(event.active);
  if (event.stage === 'interrupted') return '报告中断';
  if (event.action === 'hold') return '保持' + policy(event.active);
  return esc(actions[event.action] || '观测');
}
function application(e) {
  const report = e?.sample?.extras?.application;
  return e?.measured || (report?.state === 'fresh' ? report : null);
}
function observation(e) {
  const sample = e.sample;
  const light = sample.extras?.light_wakers;
  const load = Number.isFinite(sample.busy) ? '观测 CPU ' + percent(100 * sample.busy) : '已获取负载采样';
  return light ? `${load}，${esc(light)} 个低占用唤醒线程` : load;
}
function feedback(e) {
  const report = application(e);
  if (report) {
    const owner = report.policy ? policy(report.policy) + ' · ' : '';
    return `${owner}应用 P99 ${fmt(report.p99_ms, 3)} ms，进度 ${fmt(report.progress_per_s, 1)} 块/s`;
  }
  if (e.stage === 'interrupted') return '应用报告中断';
  if (e.kernel_ops != null) return `内核回读 · ${esc(e.kernel_ops || 'Linux 默认')}`;
  return '仅观测负载';
}
function steps(items) {
  return `<div class="steps">${items.map(([label, text, symbol]) => `<div class="step"><span class="node">${icon(symbol, 14)}</span><div><div class="step-label">${label}</div><div class="step-detail">${text}</div></div></div>`).join('')}</div>`;
}
export function liveEventDetail(e) {
  return steps([
    ['感知', observation(e), 'Search'],
    ['决策', reason(e), 'GitBranch'],
    [e.backend === 'dry-run' ? '模拟决策' : '执行', eventLabel(e), 'Zap'],
    ['反馈', feedback(e), 'Check'],
  ]);
}
function noEvents(h) {
  const agent = h.agent;
  if (!agent || agent.read_error) return '无法读取 Agent 状态，正在重试';
  if (!agent.processes.length)
    return agent.consoles ? '交互终端已开启，实时决策需接入 run 或 goal 的 JSONL 输出' : '等待启动资源管控任务';
  if (agent.processes.length > 1) return '多个资源管控任务同时运行，暂无法确定目标任务';
  if (agent.age > 30) return '最近一次输出已超过 30 秒';
  return '等待调度决策或可读取的采样记录';
}
function decisionPanel(h, events) {
  const last = events.at(-1);
  const text = last
    ? (last.reported_ms ? `<small>最近决策 ${clock(last.reported_ms)} · ${policy(last.active)}</small>` : '') + liveEventDetail(last)
    : steps([
        ['主机观测', `近 10 秒 CPU 等待压力 ${percent(h.pressure.cpu)}`, 'Activity'],
        ['调度状态', `内核当前使用 ${scheduler(h)}${h.state === 'disabled' ? '调度' : ''}`, 'ShieldCheck'],
        ['决策记录', noEvents(h), 'Clock3'],
      ]);
  return `<aside class="agent-panel"><div class="card-head"><h2>${icon('Workflow')}Agent 决策</h2>${last ? button('live-event-' + (events.length - 1), '详情') : ''}</div>
   ${text}<div class="actions">${last ? button('current-decision', '查看决策时间线') : button('replay-decision', '回放一次策略切换', 'CirclePlay')}</div></aside>`;
}
function metrics(h, series) {
  const used =
    series?.at(-1)?.memory ??
    (h.memory && Number.isFinite(h.available) ? 100 * (1 - h.available / h.memory) : null);
  const capacity =
    h.memory && Number.isFinite(h.available)
      ? fmt((h.memory - h.available) / 1048576, 2) + ' / ' + fmt(h.memory / 1048576, 2) + ' GiB'
      : '内存数据缺失';
  const rows = [
    ['CPU 使用率', 'Cpu', 'default', percent(h.usage.cpu), h.cpus + ' 个逻辑核'],
    ['内存使用率', 'MemoryStick', 'throughput', percent(used), capacity],
    ['系统负载', 'Gauge', 'latency', fmt(h.load?.[0], 2), '近 1 分钟平均负载'],
    [
      '当前调度策略',
      'Zap',
      h.ops === 'oe_latency' ? 'latency' : h.ops === 'oe_throughput' ? 'throughput' : 'default',
      scheduler(h),
      h.state === 'disabled' ? 'sched_ext 已停用' : esc(h.ops || '等待内核回读'),
    ],
  ];
  return `<div class="metrics live-metrics">${rows.map(([label, symbol, tone, value, note]) => `<section class="panel metric ${tone}"><div class="caption"><span class="ico">${icon(symbol, 17)}</span>${label}</div><div class="value">${value}</div><div class="sub">${note}</div></section>`).join('')}</div>`;
}
function trend() {
  return `<div class="plot resource"><div class="card-head"><h2>${icon('ChartSpline')}资源趋势</h2><div class="segment">${[1, 5, 15].map((n) => `<button data-minutes="${n}" class="${minutes === n ? 'on' : ''}">${n} 分钟</button>`).join('')}</div></div>
   <div class="legend"><span class="legend-key"><i></i>CPU 使用率</span><span class="legend-key"><i class="key-load-1"></i>内存使用率</span></div>
   <div class="live-plot"><canvas id="live-chart" aria-label="整机 CPU 与内存使用率趋势"></canvas><div id="live-tip" hidden></div></div>
   <div class="trend-nav"><span id="trend-start"></span>
     <input type="range" id="trend-time" aria-label="拖动查看更早的资源趋势" title="向左拖动查看更早的数据">
     <button id="trend-now" class="link"></button>
     <button id="trend-detail" class="link"></button>
   </div></div>`;
}

function eventList(h, events, filter, short = false, learning = false) {
  const options = { all: '全部', switch: '切换', rollback: '回滚', experience: '经验' };
  const selected = events
    .map((e, index) => ({ e, index }))
    .filter(({ e, index }) => {
      if (filter === 'rollback') return e.rollback;
      if (filter === 'switch') return e.action === 'switch';
      if (filter === 'experience') return e.learning || e.decision_source === 'experience';
      const next = events[index + 1];
      return (
        !short ||
        e.rollback ||
        e.learning ||
        !next ||
        eventLabel(e) !== eventLabel(next) ||
        e.decision_source !== next.decision_source
      );
    })
    .reverse();
  const rows = selected
    .slice(0, short ? 4 : 160)
    .map(({ e, index }) => {
      const stamp = Number.isFinite(e.t) ? fmt(e.t, 3) + ' s' : '#' + esc(e.index);
      return `<button class="live-event" data-do="live-event-${index}"><span class="mono">${stamp}</span><b class="${e.rollback ? 'bad' : ''}">${eventLabel(e)}</b><span>${reason(e)}</span><small>${esc(origins[e.decision_source] || '系统观测')}</small>${icon('ChevronRight', 15)}</button>`;
    })
    .join('');
  const filters = `<div class="segment">${Object.entries(options)
    .map(
      ([key, name]) =>
        `<button data-do="events-${key}" class="${filter === key ? 'on' : ''}">${name}</button>`,
    )
    .join('')}</div>`;
  return `<section class="panel results live-events"><div class="card-head"><h2>${icon('GitBranch')}${short ? '最近调度事件' : learning ? '经验事件' : '决策时间线'}</h2>${short ? button('timeline', '查看全部') : learning ? '' : filters}</div>
  ${rows || `<div class="idle-row">${icon('Clock3', 18)} ${events.length ? '当前筛选范围内暂无事件' : short ? '等待新的调度事件' : noEvents(h)}${short || learning ? '' : button('rollback-demo', '回放反馈中断与恢复', 'CirclePlay')}</div>`}</section>`;
}
let coreSamples = [];
let coreSource;
// 主机、内核、CPU 配置变化或时间倒退时丢弃旧序列，避免把两段不同来源的数据连成趋势。
function sampleCores(h) {
  const source = JSON.stringify([h.host, h.kernel, h.cpus]);
  const time = h.timestamp;
  if (source !== coreSource || time < coreSamples.at(-1)?.time) coreSamples = [];
  coreSource = source;
  if (time === coreSamples.at(-1)?.time) return;
  coreSamples = coreSamples.filter(p => time - p.time <= 60000);
  coreSamples.push({ time, usage: h.usage });
}

function cores(h) {
  const colors = ['#315fea', '#008f82', '#8051cf', '#c36b18'];
  const cards = Object.keys(h.usage).filter(k => /^cpu[0-9]+$/.test(k)).map((key, i) => {
    const values = [];
    let path = '', prev;
    for (const {time, usage} of coreSamples) {
      const v = usage[key];
      if (!Number.isFinite(v)) continue;
      values.push(v);
      const x = 300 - (h.timestamp - time) / 200;
      path += (time - prev < 3000 ? 'L' : 'M') + x + ' ' + (60 - v * 0.6);
      prev = time;
    }
    const avg = values.length ? values.reduce((a,b) => a+b, 0) / values.length : null;
    const peak = values.length ? Math.max(...values) : null;
    const v = h.usage[key];
    return `<div class="core-load" style="--accent:${colors[i % colors.length]}">
      <div><b>${key.toUpperCase()}</b><strong>${percent(v)}</strong></div>
      <svg viewBox="0 -3 300 66" preserveAspectRatio="none" role="img" aria-label="${key} 最近 60 秒使用率，范围 0 到 100%">
        <path d="M0 0H300 M0 30H300 M0 60H300" stroke="var(--line)" stroke-dasharray="4 3"/>
        <path d="${path}" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/>
        ${Number.isFinite(v) ? `<circle cx="300" cy="${60-v*0.6}" r="3" fill="currentColor"/>` : ''}
      </svg>
      <div class="core-time"><span>60 秒前</span><span>30 秒前</span><span>现在</span></div>
      <div><span>平均 ${percent(avg)}</span><span>峰值 ${percent(peak)}</span></div>
    </div>`;
  }).join('');
  return `<section class="panel results"><div class="card-head"><h2>${icon('Cpu')}分核占用 · 实时</h2></div>
    <div class="core-list">${cards}</div>
    <div class="core-pressure"><b>整机压力 · 近 10 秒均值</b>
      <span>CPU 等待 <b>${percent(h.pressure.cpu)}</b></span>
      <span>I/O 等待 <b>${percent(h.pressure.io)}</b></span>
      ${button('history-analysis', '查看历史性能对比')}</div></section>`;
}

const measures = {
  p99_ms: ['尾延迟 P99', 'ms', 3, -1],
  qps: ['请求吞吐量', '次/s', 1, 1],
  blocks_per_s: ['后台吞吐量', '块/s', 1, 1],
  progress_per_s: ['任务处理速率', '块/s', 1, 1],
  wait_ms: ['累计调度等待', 'ms', 2, -1],
  wait_pct: ['调度等待占比', '%', 1, -1],
  p50_ms: ['响应延迟 P50', 'ms', 3, -1],
  p95_ms: ['响应延迟 P95', 'ms', 3, -1],
  error_pct: ['错误率', '%', 2, -1],
  wake_ms: ['唤醒延迟', 'ms', 3, -1],
  misses: ['超期次数', '次', 0, -1],
  agent_cpu_pct: ['控制器 CPU（单核）', '%', 2, -1],
  met_pct: ['P99 达标窗口占比', '%', 1, 1],
};
const valid = (v) => Number.isFinite(v) && v >= 0;

function currentPerformance(h, events) {
  if (h.performance) return h.performance;
  const points = [], switches = [];
  for (const event of events) {
    if (!valid(event.t)) continue;
    const report = application(event);
    const p = { t: event.t, wake_ms: event.sample.wake_ms };
    for (const key of Object.keys(measures))
      if (valid(report?.[key])) p[key] = report[key];
    points.push(p);
    if (event.backend !== 'dry-run' && (event.action === 'switch' || event.rollback))
      switches.push({ t: event.t, active: event.active, rollback: event.rollback });
  }
  return { points, switches, state: 'agent' };
}

// 两组配置不一致时只展示不匹配提示；缺少有效基线的指标不能计算百分比变化。
function comparePerformance(view) {
  if (view.mismatch)
    return '<p class="panel results note">两组实验的配置或版本不同，已跳过策略对比。</p>';
  if (!view.comparison) return '';
  const [base, candidate] = view.comparison;
  const rows = Object.entries(measures).map(([key, [name, unit, digits, direction]]) => {
    const a = base[key], b = candidate[key];
    if (!valid(a) || !valid(b)) return '';
    const change = a ? (Number((100 * (b - a) / a).toFixed(2)) || 0) : null;
    const tone = !change ? '' : change * direction > 0 ? 'good' : 'bad';
    return `<tr><td>${name}（${unit}）</td><td>${fmt(a, digits)}</td><td>${fmt(b, digits)}</td>
      <td class="${tone}">${change === null ? '—' : (change > 0 ? '+' : '') + fmt(change, 2) + '%'}</td></tr>`;
  }).join('');
  return rows ? `<section class="panel results"><div class="card-head"><h2>${icon('ChartSpline')}策略效果对比</h2>
    <span class="note">同配置 · 单次全程汇总</span></div>
    <div class="scroll perf-table"><table><thead><tr><th>指标</th><th>默认调度</th><th>自适应调度</th><th>相对默认变化</th></tr></thead>
    <tbody>${rows}</tbody></table></div></section>` : '';
}

function performancePanels(view) {
  const { points = [], target, summary, state } = view;
  const last = summary ?? points.at(-1) ?? {};
  const values = { ...last };
  const windows = points.filter(p => valid(p.p99_ms));
  if (windows.length && valid(target))
    values.met_pct = 100 * windows.filter(p => p.p99_ms <= target).length / windows.length;
  const status = { invalid: '实验记录暂时无法解析，正在重试', stale: '采样已停止', waiting: '等待实验数据' }[state];
  const cards = Object.entries(measures).filter(([key]) => valid(values[key]))
    .map(([key, [name, unit, digits]]) => {
      const over = key === 'p99_ms' && valid(target) && values[key] > target;
      return `<div><span>${name}</span><strong class="${over ? 'bad' : ''}">${fmt(values[key], digits)}<small>${unit}</small></strong></div>`;
    }).join('');
  const keys = ['p99_ms','blocks_per_s','progress_per_s','qps','wake_ms','p95_ms','p50_ms','wait_ms','wait_pct']
    .filter(key => points.some(p => valid(p[key]))).slice(0, 2);
  const charts = keys.map(key => {
    const [name, unit] = measures[key];
    const goal = key === 'p99_ms' && valid(target) ? `<span class="perf-goal">目标 ≤ ${fmt(target, 2)} ms</span>` : '';
    return `<div><div class="card-head"><b>${name} · ${unit}</b>${goal}</div>
      <canvas data-window="${key}" aria-label="${name}随采样时间变化"></canvas></div>`;
  }).join('');
  return `<section class="panel results perf-app"><div class="card-head"><h2>${icon('Activity')}应用与调度表现</h2>
    </div>
    ${status || !cards ? `<p class="note">${status || '等待应用或调度采样'}</p>` : ''}
    ${cards ? `<div class="numbers perf-values">${cards}</div>` : ''}
    ${charts ? `<div class="perf-charts">${charts}</div>` : ''}
    </section>`;
}

function livePerformance(h, events) {
  const view = currentPerformance(h, events);
  return `${performancePanels(view)}
    ${cores(h)}${comparePerformance(view)}`;
}
export function drawLive(monitor) {
  const charts = document.querySelectorAll('[data-window]');
  if (charts.length && monitor.host) {
    const { agent } = monitor.host;
    const events = agent && !agent.read_error && agent.age <= 30 ? agent.events : [];
    const view = currentPerformance(monitor.host, events);
    charts.forEach(canvas => {
      const key = canvas.dataset.window;
      windowPlot(canvas, view.points || [], key, key === 'p99_ms' ? view.target : null, view.switches || []);
    });
  }
  const canvas = $('#live-chart');
  const series = monitor.series;
  if (!canvas || !series?.length) return;
  const view = resourcePlot(canvas, series, minutes, pinnedEnd, detail);
  if (!view) return;
  const { start, end, earliest, latest, duration, lookup } = view;
  const slider = $('#trend-time');
  const now = $('#trend-now');
  const following = end === latest;
  pinnedEnd = following ? null : end;
  $('#trend-start').textContent = detail ? clock(earliest) : `${clock(start)} – ${clock(end)}`;
  canvas.setAttribute('aria-label', `整机 CPU 与内存使用率趋势，${detail ? '每格 2 秒' : '最近 ' + minutes + ' 分钟'}`);
  slider.hidden = now.hidden = !detail;
  const toggle = $('#trend-detail');
  toggle.textContent = detail ? '查看全段' : '2 秒细看';
  toggle.onclick = () => {
    detail = !detail;
    pinnedEnd = null;
    drawLive(monitor);
  };
  slider.max = (latest - earliest - duration) / LIVE_TICK_MS;
  slider.value = Math.round((start - earliest) / LIVE_TICK_MS);
  slider.setAttribute('aria-valuetext', `${clock(start)} 至 ${clock(end)}`);
  slider.disabled = slider.max === '0';
  now.textContent = following ? '实时跟随' : '回到最新';
  now.disabled = following;
  slider.oninput = () => {
    pinnedEnd = earliest + duration + slider.valueAsNumber * LIVE_TICK_MS;
    drawLive(monitor);
  };
  now.onclick = () => {
    pinnedEnd = null;
    drawLive(monitor);
  };
  const tip = $('#live-tip');
  tip.hidden = true;
  canvas.onpointermove = (e) => {
    const point = lookup(e.offsetX);
    if (!point) {
      tip.hidden = true;
      return;
    }
    tip.textContent = `${clock(point.time)}　CPU ${percent(point.cpu)}　内存 ${percent(point.memory)}`;
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(canvas.clientWidth - tip.offsetWidth, e.offsetX + 8)) + 'px';
  };
  canvas.onpointerleave = () => {
    tip.hidden = true;
  };
  document.querySelectorAll('[data-minutes]').forEach(
    (button) =>
      (button.onclick = () => {
        minutes = Number(button.dataset.minutes);
        detail = false;
        pinnedEnd = null;
        document
          .querySelectorAll('[data-minutes]')
          .forEach((el) => el.classList.toggle('on', el === button));
        drawLive(monitor);
      }),
  );
}
export function renderLive(monitor, page, filter) {
  // A refresh replaces the dashboard DOM. Keep an active drag uninterrupted.
  if ($('#trend-time:active') && (page === 'overview' || page === 'performance')) return;
  const restoreSliderFocus = document.activeElement?.id === 'trend-time';
  if (!$('#live-chart')) pinnedEnd = null;
  const h = monitor.host;
  if (h) sampleCores(h);
  const body = $('#content');
  const status = $('#agent-state');
  const server = $('#machine');
  if (!h) {
    const message = { loading: '正在读取服务器…', offline: '离线模式', unavailable: '服务器未连接' }[
      monitor.mode
    ];
    status.textContent = message;
    server.title = '查看连接信息';
    server.innerHTML = icon('Server', 16) + '连接信息';
    body.innerHTML = `<section class="panel empty">${icon('Server', 26)}<p>${monitor.mode === 'loading' ? '正在获取服务器信息…' : monitor.mode === 'offline' ? '当前服务使用本地归档' : '暂时无法读取主机数据，将自动重试'}</p>${button('archive', '打开历史回放', 'History')}</section>`;
    $('#footer').innerHTML = '';
    return;
  }
  const agent = h.agent;
  const events = agent && !agent.read_error && agent.age <= 30 ? agent.events : [];
  const label = processLabel(agent);
  const tone = !agent || agent.read_error ? 'failed'
    : agent.age > 30 ? 'delayed'
    : agent.processes.length === 1 && !events.length ? 'waiting'
    : agent.processes[0]?.mode === 'observe' ? 'observing'
    : agent.processes.length || agent.consoles ? 'running' : '';
  status.innerHTML = `<span class="agent-flag ${tone}">${label}</span>`;
  const name = [h.vendor, h.product].filter(Boolean).join(' · ') || h.host;
  server.innerHTML = `<i class="live-dot"></i><b>${esc(name)}</b><span>${esc(h.system || h.kernel)}</span><span>${h.cpus} 核 · ${fmt(h.memory / 1048576, 2)} GiB</span>${icon('ChevronRight', 15)}`;
  server.title = esc(h.host) + ' · 查看实时服务器详情';
  if (page === 'overview') {
    body.innerHTML =
      metrics(h, monitor.series) +
      `<section class="panel stage"><div class="split">${trend()}${decisionPanel(h, events)}</div></section>` +
      eventList(h, events, 'all', true);
  } else if (page === 'timeline') {
    body.innerHTML =
      eventList(h, events, filter) +
      `<section class="panel results"><div class="card-head"><h2>${icon('ShieldCheck')}内核回读</h2>${button('host', '服务器详情')}</div>
    <div class="inline memory-kinds"><span>${scheduler(h)}</span><span>加载序号 ${esc(h.seq || '—')}</span><span>近期回滚 ${events.length ? events.filter((e) => e.rollback).length + ' 次' : '—'}</span></div></section>`;
  } else if (page === 'performance') body.innerHTML = livePerformance(h, events);
  else
    body.innerHTML =
      `<section class="panel results"><div class="card-head"><h2>${icon('BookOpen')}当前任务经验</h2>${button('archive', '查看历史经验库', 'History')}</div><p class="note">${events.length ? `最近 ${events.length} 次采样 · ${events.filter((e) => e.learning?.mode === 'record').length} 条新记录 · ${events.filter((e) => e.learning?.mode === 'reuse' && e.learning.started).length} 次复用` : '等待当前任务的经验记录'}</p></section>` +
      eventList(h, events, 'experience', false, true);
  $('#footer').innerHTML =
    `<span>${icon('Clock3', 14)}最近采集 ${clock(h.timestamp)} · 每秒刷新</span><button class="foot-link" data-do="host">${icon('Server', 14)}服务器详情</button>`;
  drawLive(monitor);
  if (restoreSliderFocus) $('#trend-time')?.focus({ preventScroll: true });
}
