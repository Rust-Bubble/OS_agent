import { renderLive, drawLive, liveEventDetail } from './live.js';
import { libraryView, studyDetail, priorDetail } from './library.js';
import { icon } from './icons.js';
import {
  loadArchive,
  explain,
  goals,
  arms,
  policies,
  actions,
  origins,
  status,
  fmt,
  pct,
  median,
  compare,
  change,
  pathBase,
  escape as esc,
} from './data.js';
import { plot, spark } from './chart.js';

const $ = (selector) => document.querySelector(selector);
const content = $('#content');
const drawer = $('#drawer');
const pages = {
  overview: ['LayoutDashboard', '系统总览'],
  timeline: ['GitBranch', '调度决策'],
  performance: ['ChartNoAxesColumn', '性能分析'],
  library: ['BookOpen', '经验库'],
};
const state = {
  page: location.hash === '#performance' ? 'performance' : 'overview',
  batch: 'confirm',
  scene: '0',
  round: '0',
  arm: 'adaptive',
  live: true,
  goal: null,
  base: 'native',
  scope: 'all',
  cursor: 0,
  speed: 1,
  zoom: 1,
  mode: 'load',
  visible: [true, true],
  filter: 'all',
  expanded: new Set(),
};
let archive, batch, scene, run;
let playing = false,
  frame,
  last,
  chart,
  hover = null;
const isGoal = () => state.goal !== null;
const isNative = () => run?.arm === 'native';
const atIndex = () => run.samples.findLastIndex((e) => e.t <= state.cursor);
const current = () => run.samples[atIndex()];
const time = (t, digits = 3) => (run.byIndex ? '#' + Math.floor(t) : fmt(t, digits) + ' s');
const armLabel = (key) => arms[key] || esc(key);
const performanceArms = ['native', 'adaptive'];
const nameFor = (key) => policies[key] || '暂无数据';
const unit = (v, d, suffix) => (Number.isFinite(v) ? fmt(v, d) + suffix : '暂无数据');
const percent = (v) => (Number.isFinite(v) ? unit(v * 100, 2, '%') : '暂无数据');
const tone = (e) => (e?.rollback || ['debounce', 'cooldown'].includes(e?.action) ? 'warn' : esc(e?.active));
const sourcePath = () =>
  pathBase + (isGoal() ? 'confirm/recheck/' + state.goal + '/' : state.batch + '/results/');
const lineName = () => (isGoal() ? 'agent.jsonl' : run.name + '.jsonl');
const tag = (label, color = 'default') => `<span class="tag ${esc(color)}">${label}</span>`;
const subtitle = (label, value) => `<div class="kv"><span>${label}</span><strong>${value}</strong></div>`;
const missing = '<div class="empty">暂无数据</div>';
const button = (action, label, symbol = '', style = 'btn', title = '') =>
  `<button class="${style}" data-do="${action}" ${title ? `title="${title}" aria-label="${title}"` : ''}>${symbol ? icon(symbol, 16) : ''}${label}</button>`;
function select(key, options, selected, label, symbol = '') {
  return `<label class="select ${key}">${symbol ? icon(symbol, 16) : ''}<select aria-label="${label}" data-key="${key}">${Object.entries(
    options,
  )
    .map(
      ([value, text]) =>
        `<option value="${esc(value)}" ${String(selected) === value ? 'selected' : ''}>${esc(text)}</option>`,
    )
    .join('')}</select>${icon('ChevronDown', 15)}</label>`;
}
function resetRun() {
  stop();
  state.filter = 'all';
  state.zoom = 1;
  hover = null;
  state.expanded.clear();
  batch = archive.batches[state.batch];
  scene = batch.scenes[state.scene];
  run = isGoal() ? archive.goals[state.goal] : scene?.rounds[state.round]?.[state.arm];
  state.cursor = run?.initial ?? 0;
}
function navigate(page) {
  stop();
  hover = null;
  state.page = page;
  render();
  window.scrollTo(0, 0);
}
function scenePicker() {
  const options = {};
  for (const [key, group] of Object.entries(archive.batches)) {
    for (const [id, scenario] of Object.entries(group.scenes)) {
      const [, seconds, period, delay] = scenario.workload;
      const title = !period ? '纯计算负载' : delay ? '周期任务中途加入' : '周期唤醒';
      options[key + '/' + id] =
        title + (period ? ' · ' + period + ' ms' : '') + (key === 'confirm' ? '' : ' · ' + seconds + ' 秒');
    }
  }
  for (const [key, name] of Object.entries(goals)) options['goal/' + key] = name;
  const active = isGoal() ? 'goal/' + state.goal : state.batch + '/' + state.scene;
  return select('workload', options, active, '工作负载', 'Layers');
}
function header() {
  const live = state.live;
  $('#top').innerHTML =
    `<a class="brand" href="#" data-do="overview"><img src="logo.png" alt="">Cronus Agent</a>
    <nav>${Object.entries(pages)
      .map(([key, [symbol, label]]) =>
        button(key, label, symbol, 'nav-item ' + (state.page === key ? 'selected' : '')),
      )
      .join('')}</nav>
    <div class="tools"><div class="segment mode-switch">${button('live', '实时监控', 'RadioTower', live ? 'on' : '')}${button('archive', '历史回放', 'History', live ? '' : 'on')}</div></div>`;
  $('#warning').innerHTML = '';
  const title = `<h1>${pages[state.page][1]}</h1>`;
  if (live) {
    $('#context').innerHTML =
      `<div class="title">${title}<span id="agent-state"></span></div><div class="controls"><button id="machine" data-do="host"></button>${button('refresh', '', 'RefreshCcw', 'square', '刷新服务器')}</div>`;
    $('#footer').innerHTML = '';
    return;
  }
  if (!archive) {
    $('#context').innerHTML = title;
    $('#footer').innerHTML = '';
    return;
  }
  if (state.page === 'library') {
    $('#context').innerHTML =
      title + `<div class="platform">${icon('History', 15)}历史运行 · 经验记录与后续决策</div>`;
    $('#footer').innerHTML = `<span>${icon('Database', 14)} 已归档的策略与应用反馈</span>`;
    return;
  }
  const sourceBatch = isGoal() ? archive.batches.confirm : batch;
  const cpu = (isGoal() ? run.start?.cpus : sourceBatch.plan.env?.cpus)?.join('、') ?? '—';
  const rounds = Object.fromEntries(
    Object.keys(scene?.rounds || {}).map((k) => [k, `第 ${Number(k) + 1} 轮`]),
  );
  const perf = state.page === 'performance';
  const armsForScene = Object.fromEntries(
    (scene?.arms || []).filter((k) => !perf || performanceArms.includes(k)).map((k) => [k, armLabel(k)]),
  );
  const controls =
    !scene || isGoal()
      ? ''
      : (perf
          ? select(
              'scope',
              { all: `全部 ${Object.keys(rounds).length} 轮`, ...rounds },
              state.scope,
              '统计范围',
            )
          : select('round', rounds, state.round, '运行轮次')) +
        select('arm', armsForScene, state.arm, '调度方案');
  $('#context').innerHTML = `<div><div class="title">${title}</div>
      <div class="platform">${icon('History', 14)}历史回放 <i></i> ${esc(sourceBatch.system)} <i></i> 工作负载绑定 CPU ${esc(cpu)}</div></div>
      <div class="controls">${scenePicker()}${controls}${button('config', '数据来源', 'Database', 'btn')}</div>`;
  const issues = (isGoal() ? run : batch).issues;
  $('#warning').innerHTML = issues.length
    ? `<details class="notice"><summary>数据不完整 · ${issues.length} 项　${esc(issues[0])}</summary>${issues
        .slice(1)
        .map((i) => `<p>${esc(i)}</p>`)
        .join('')}</details>`
    : '';
  $('#footer').innerHTML =
    `<span>${icon('Server', 14)} ${esc(sourceBatch.system)} · Linux ${esc(sourceBatch.plan.host?.kernel)}</span>${button('config', issues.length ? '数据不完整' : '查看归档信息', issues.length ? 'TriangleAlert' : 'FileSearch', 'foot-link')}`;
}
function metric(label, value, symbol, type, detail, graph = '') {
  return `<section class="panel metric ${esc(type)}"><div class="caption"><span class="ico">${icon(symbol, 17)}</span>${label}</div>
    <div class="value">${value}</div><div class="sub">${detail}</div>${graph ? `<canvas class="spark" data-graph="${graph}" aria-hidden="true"></canvas>` : ''}</section>`;
}
function metricRow() {
  const e = current(),
    policy = isNative() ? 'default' : e?.active;
  const prev = run.samples[atIndex() - 1];
  const wait = isNative() ? '无 Agent' : run.samples.length ? '等待首个样本' : '暂无数据';
  const kernel = e?.kernel_ops || (e?.kernel_ops === '' ? 'Linux 默认' : null);
  const readback =
    e && kernel && (e.active === 'default' ? e.kernel_ops === '' : e.kernel_ops === 'oe_' + e.active);
  const available = !!e && Number.isFinite(e.enable_seq);
  const cpuSet = batch.plan.env?.cpus;
  const percentValue = (num) =>
    Number.isFinite(num) ? `${fmt(100 * num, 2)}<small>%</small>` : e ? '暂无数据' : wait;
  const sub =
    e?.action === 'switch'
      ? `${nameFor(e.before)} ${icon('ArrowRight', 13)} ${nameFor(e.active)}`
      : e
        ? actions[e.action]
        : isNative()
          ? 'SCHED_OTHER'
          : wait;
  const seq = available
    ? `加载序号　${prev?.enable_seq != null && prev.enable_seq !== e.enable_seq ? esc(prev.enable_seq) + ' → ' : ''}${e.enable_seq}`
    : isNative()
      ? '原生对照'
      : wait;
  return (
    metric(
      '工作组 CPU',
      percentValue(e?.sample.busy),
      'Cpu',
      'default',
      e ? `观测范围 · ${cpuSet?.length ?? '—'} 核` : '绑定 CPU 集',
      e ? 'busy' : '',
    ) +
    metric(
      'CPU 等待压力',
      percentValue(e?.sample.pressure),
      'Activity',
      'throughput',
      e ? 'CPU PSI · some' : 'CPU PSI',
      e ? 'pressure' : '',
    ) +
    metric(
      '当前策略',
      policy ? `${nameFor(policy)}<span class="policy-dot"></span>` : wait,
      'Zap',
      policy || 'observed',
      sub,
    ) +
    metric(
      '内核回读',
      `<span class="kernel">${esc(kernel || (isNative() ? 'Linux 默认' : e ? '暂无数据' : wait))}</span>${readback ? icon('CircleCheck', 21) : ''}`,
      'ShieldCheck',
      'success',
      seq,
    )
  );
}
function reason(e) {
  if (!e) return run.samples.length ? '等待首个样本' : '暂无数据';
  return explain(e);
}
function summary(e) {
  if (e.rollback) return '回滚至' + nameFor(e.active);
  if (e.action === 'switch') return (e.stage === 'verify_trial' ? '试探' : '切换至') + nameFor(e.active);
  if (e.stage === 'interrupted') return '应用报告中断';
  if (e.stage === 'recovering') return '重新收集有效窗口';
  if (e.resumed) return '观测已恢复';
  if (e.action === 'debounce' && e.decision_source === 'thread_wake') return '发现低占用唤醒线程';
  if (e.action === 'hold') return '保持' + nameFor(e.active);
  return actions[e.action] || '暂无数据';
}
function aside() {
  const e = current();
  const head = `<div class="card-head"><h2>${icon('Workflow', 19)}决策详情</h2>${e ? `<span class="mono">${time(e.t, 6)}</span>` : ''}</div>`;
  if (!e) return head + `<div class="empty">${reason(e)}</div>`;
  const prev = run.samples[atIndex() - 1];
  const steps = [
    [
      '负载感知',
      `工作组运行在 ${unit(e.sample.extras?.workload_features?.cores, 2, ' 核')}，CPU 等待 ${percent(e.sample.pressure)}`,
    ],
    ['决策依据', reason(e)],
    [
      actions[e.action] || '执行动作',
      `<span class="flow">${tag(nameFor(e.before), e.before)}${icon('ArrowRight', 16)}${tag(nameFor(e.active), e.active)}</span>`,
    ],
    [
      '内核核验',
      e.kernel_ops != null
        ? `<b class="mono">${esc(e.kernel_ops || 'Linux 默认')}</b>　<span class="muted">序号 ${prev && prev.enable_seq !== e.enable_seq ? esc(prev.enable_seq) + ' → ' : ''}${esc(e.enable_seq ?? '—')}</span>`
        : '暂无数据',
    ],
  ];
  if (e.action === 'debounce' || e.action === 'cooldown')
    steps[2][1] = `候选 ${nameFor(e.desired)}，当前${nameFor(e.active)}`;
  return (
    head +
    `<div class="steps">${steps.map(([label, detail], i) => `<div class="step"><span class="node">${icon(['Search', 'GitBranch', 'Zap', 'Check'][i], 14)}</span><div><div class="step-label">${label}${i === 1 ? `<span>${origins[e.decision_source] || '—'}</span>` : ''}</div><div class="step-detail">${detail}</div></div></div>`).join('')}</div>
    <div class="actions">${button('raw', '原始事件', 'Braces')}${button('threads', '核对线程', 'Network')}${e.decision_source === 'experience' ? button('prior', '经验依据', 'BookOpen') : ''}</div>`
  );
}
function chartBox(mode) {
  const active = mode === 'load';
  const legends = active
    ? ['工作组 CPU', 'CPU 等待压力']
    : mode === 'goal'
      ? ['应用 P99 · ms', '报告缺失']
      : ['主动切换 · 次/s'];
  return `<div class="card-head"><h2>${icon('ChartSpline', 20)}${mode === 'goal' ? '应用反馈窗口' : '工作组负载'}</h2>
    <div class="inline">${mode === 'goal' ? '' : `<div class="segment">${button('load', 'CPU 与 PSI', '', active ? 'on' : '')}${button('wake', '主动切换', '', '' + (!active ? 'on' : ''))}</div>`}
    ${select('zoom', { 1: '1×', 2: '2×', 4: '4×' }, state.zoom, '图表缩放', 'ZoomIn')}</div></div>
    <div class="legend">${legends.map((name, i) => `<button class="legend-key ${active && !state.visible[i] ? 'off' : ''}" ${active ? `data-do="line-${i}"` : 'disabled'}><i class="key-${mode}-${i}"></i>${name}</button>`).join('')}<span class="axis-note"></span></div>
    <div class="canvas-wrap"><canvas id="trend" aria-label="${legends.join('、')}，点击采样点定位"></canvas><div id="tip" hidden></div></div>
    <div class="strip"><span>${mode === 'goal' ? '反馈' : '策略'}</span><div id="policy-strip"></div></div>`;
}
function draw() {
  const canvas = $('#trend');
  if (canvas && run.samples.length) {
    const mode = isGoal() ? 'goal' : state.mode;
    chart = plot(canvas, run, state.cursor, state.zoom, mode, state.visible, hover);
    $('.axis-note').textContent =
      (chart.split ? '纵轴断点 ∕∕　' : '') +
      (run.byIndex ? '采样序号' : isGoal() ? '相对任务启动 · s' : '相对 Agent 启动 · s');
    const pieces = [];
    for (const e of run.samples) {
      const key = isGoal() ? (e.measured ? 'fresh' : 'missing') : e.active;
      if (pieces.at(-1)?.key !== key) pieces.push({ key, t: e.t });
    }
    const names = { ...policies, fresh: '有效观测', missing: '报告缺失' };
    const strip = $('#policy-strip');
    const stripWidth = strip.clientWidth;
    strip.innerHTML = pieces
      .map(({ key, t }, i) => {
        const start = Math.max(t, chart.from),
          end = Math.min(pieces[i + 1]?.t ?? run.duration, chart.to);
        if (end <= start) return '';
        const width = (100 * (end - start)) / (chart.to - chart.from);
        const left = (100 * (start - chart.from)) / (chart.to - chart.from);
        return `<button class="${esc(key)}" data-t="${t}" style="left:${left}%;width:${width}%" title="${time(t, 6)} · ${names[key]}">${width * stripWidth >= 5600 ? names[key] : ''}</button>`;
      })
      .join('');
  }
  for (const c of document.querySelectorAll('.spark'))
    spark(c, run.samples.slice(0, atIndex() + 1), c.dataset.graph);
}
function player() {
  const keys = run.groups.map((g) => run.samples[g.first]);
  return `<div class="player"><div class="transport">${button('restart', '', 'RotateCcw', 'transport-btn', '从头开始')}${button('previous', '', 'SkipBack', 'transport-btn', '上一事件')}
    ${button('play', '', playing ? 'Pause' : 'Play', 'play', playing ? '暂停' : '播放')}${button('next', '', 'SkipForward', 'transport-btn', '下一事件')}</div>
    <span id="clock" class="mono"></span><div class="rail"><input type="range" aria-label="回放位置" id="seek" min="0" max="${run.duration}" step="any" value="${state.cursor}">
    ${keys.map((e) => `<button class="tick ${e.action === 'switch' ? tone(e) : 'minor'}" style="left:${(100 * e.t) / (run.duration || 1)}%" data-t="${e.t}" title="${time(e.t, 6)} · ${summary(e)}" aria-label="跳转 ${time(e.t, 6)} ${summary(e)}"></button>`).join('')}</div>
    <span class="mono muted">${time(run.duration)}</span>${select('speed', { 0.25: '0.25×', 0.5: '0.5×', 1: '1×', 2: '2×' }, state.speed, '播放倍速')}</div>`;
}
function totals() {
  const native = isNative();
  const metricValue = (n, d, u) => (Number.isFinite(n) ? `${fmt(n, d)}<small>${u}</small>` : '暂无数据');
  const total = [
    ['定时器 P99', run.case[2] ? metricValue(run.p99, 6, 'ms') : '不适用'],
    ['计算吞吐', metricValue(run.rate, 1, '块/s')],
    ['Agent 单核占用', native ? '无 Agent' : metricValue(run.cpu, 2, '%')],
    ['峰值 RSS', native ? '无 Agent' : metricValue(run.peak, 2, 'MiB')],
  ];
  return `<section class="panel results"><div class="card-head"><h2>${icon('ChartColumn', 19)}整轮结果 <span class="muted">${run.case[1]} 秒${run.case[2] ? ` · ${run.ticks ?? '—'} 个定时点` : ''}</span></h2>
    ${button('compare', '查看同轮对照 ' + icon('ArrowRight', 16), '', 'link')}</div>
    <div class="numbers">${total.map(([label, v]) => `<div><span>${label}</span><strong>${v}</strong></div>`).join('')}</div>
    <div class="bottomline">${button('formula', '计算依据', 'CircleHelp', 'plain')}<span>运行中切换 ${native ? '无 Agent' : run.samples.length ? run.switches.length + ' 次' : '暂无数据'}　·　内核加载 ${run.seq ? run.seq[1] - run.seq[0] + ' 次' : '暂无数据'}</span></div></section>`;
}
function overview() {
  const native = isNative();
  content.innerHTML = `<div class="metrics"></div>${
    native || !run.samples.length
      ? `<section class="panel empty"><h2>${native ? 'Linux 原生调度' : '暂无数据'}</h2><p>${native ? '原生组使用 SCHED_OTHER，没有 Agent 决策日志。' : '未读取到有效决策采样。'}</p>${run.raw ? button('raw', '查看运行数据', 'FileJson') : missing}</section>`
      : `<section class="panel stage"><div class="split"><div class="plot">${chartBox(state.mode)}</div><aside id="decision"></aside></div>${player()}</section>`
  }${totals()}`;
}
function detail(e) {
  if (!e) return `<div class="empty">${reason(e)}</div>`;
  const f = e.sample.extras?.workload_features;
  const extra = e.sample.extras;
  const prev = run.samples[atIndex() - 1];
  const seq =
    e.enable_seq == null
      ? '暂无数据'
      : `${prev && prev.enable_seq !== e.enable_seq ? esc(prev.enable_seq) + ' → ' : ''}${e.enable_seq}`;
  const groups = [
    [
      '采样观测',
      [
        ['用核数', unit(f?.cores, 3, ' 核')],
        ['主动切换率', unit(f?.voluntary, 2, ' 次/s')],
        ['CPU 等待', percent(f?.cpu_wait)],
        ['I/O 等待', percent(f?.io_wait)],
        ['轻量唤醒线程', unit(extra?.light_wakers, 0, ' 个')],
      ],
    ],
    [
      '决策依据',
      [
        ['决策来源', `${origins[e.decision_source] || '—'} · ${esc(e.decision_source)}`],
        ['候选策略', nameFor(e.desired)],
        ['判断理由', reason(e)],
      ],
    ],
    [
      '执行动作',
      [
        ['动作', e.rollback ? '自动回滚' : actions[e.action]],
        ['策略变化', `${nameFor(e.before)} → ${nameFor(e.active)}`],
      ],
    ],
    [
      '内核回读',
      [
        ['调度器', esc(e.kernel_ops ?? '暂无数据') || 'Linux 默认'],
        ['加载序号', esc(seq)],
      ],
    ],
  ];
  return `<div class="card-head"><h2>${icon('Workflow')}决策详情</h2><span class="mono">${time(e.t, 6)}</span></div>
    <div class="facts">${groups.map(([title, fields]) => `<div><h3>${title}</h3>${fields.map((pair) => subtitle(...pair)).join('')}</div>`).join('')}</div>
    <div class="actions">${button('raw', '原始事件', 'Braces')}${isGoal() ? button('result', '任务结果', 'Target') : button('threads', '核对线程', 'Network')}${e.decision_source === 'experience' ? button('prior', '经验依据', 'BookOpen') : ''}</div>`;
}
function groupsList() {
  const selected = atIndex();
  const rows = [];
  for (const { first, end } of run.groups) {
    const e = run.samples[first];
    if (state.filter !== 'all' && state.filter !== e.action && !(state.filter === 'rollback' && e.rollback))
      continue;
    const count = end - first + 1;
    const active = selected >= first && selected <= end;
    rows.push(`<div class="group ${active ? 'active' : ''}"><button class="event" data-t="${e.t}"><span class="mono">${time(e.t)}</span>
      <span class="event-dot ${tone(e)}"></span><span><strong>${summary(e)}</strong><small>${count > 1 ? `${time(e.t)} – ${time(run.samples[end].t)} · ${count} 次` : (origins[e.decision_source] || '') + ' · ' + (actions[e.action] || '')}</small></span></button>
      ${count > 1 ? button('expand-' + first, state.expanded.has(first) ? '收起' : '展开', 'ChevronDown', 'fold') : ''}</div>`);
    if (count > 1 && state.expanded.has(first)) {
      rows.push(
        `<div class="children">${run.samples
          .slice(first, end + 1)
          .map(
            (s) =>
              `<button class="${s === current() ? 'selected' : ''}" data-t="${s.t}">${time(s.t, 6)}</button>`,
          )
          .join('')}</div>`,
      );
    }
  }
  return rows.join('') || '<p class="empty">没有匹配事件</p>';
}
function timeline() {
  if (!run.samples.length) return overview();
  const options = Object.fromEntries(
    Object.entries(actions).filter(([key]) => run.samples.some((e) => e.action === key)),
  );
  content.innerHTML = `<section class="panel"><div class="split chronology"><div class="event-list"><div class="card-head"><h2>${icon('GitBranch')}决策事件 <span class="muted">${run.samples.length} 次采样</span></h2>
    ${select('filter', { all: '全部动作', ...options }, state.filter, '筛选动作', 'ListFilter')}</div><div id="event-groups"></div></div>
    <aside id="detail"></aside></div>${player()}</section>${totals()}`;
}
function goalFacts() {
  const end = state.cursor >= run.duration && run.result;
  const e = current(),
    assessment = end?.assessment || e?.assessment;
  const recovered = run.result?.transitions?.some(
    (t) => t.index > 0 && t.stage === 'tracking' && t.index <= e?.index,
  );
  const measured = e?.measured;
  const app = end?.outcome || measured;
  const progress =
    app?.progress_ok === false
      ? '应用进度未达标'
      : app?.progress_ok === true
        ? '应用进度已达标'
        : '应用进度证据不足';
  const observed =
    e?.stage === 'interrupted'
      ? '应用报告中断'
      : e?.stage === 'recovering'
        ? '正在恢复观测'
        : recovered && run.result?.recoveries
          ? '观测已恢复'
          : measured
            ? '观测正常'
            : '缺少应用报告';
  const restored = end?.restored ? '已恢复默认调度' : e ? nameFor(e.active) : '等待首个样本';
  const goalValue = run.start?.min_progress;
  return `<div class="card-head"><h2>${icon('Target')}目标判定</h2>${tag(status[assessment?.status] || '证据不足', assessment?.status === 'missed' ? 'warn' : 'default')}</div>
    <div class="verdict">${[restored, observed, progress]
      .map((s, i) => {
        const warning = (i === 2 && !app?.progress_ok) || (i === 1 && !measured);
        return `<div class="${warning ? 'warning' : ''}">${icon(warning ? 'CircleAlert' : 'CircleCheck', 17)}${s}</div>`;
      })
      .join('')}</div>
    ${subtitle('双目标达标', `${esc(assessment?.met ?? '—')} / ${esc(assessment?.available ?? '—')} 个有效窗（需 ${esc(assessment?.required ?? '—')} 个）`)}
    ${subtitle('报告所属策略', measured ? nameFor(measured.policy) : '暂无数据')}
    ${subtitle('应用 P99', unit(measured?.p99_ms, 6, ' ms'))}${subtitle('进度', unit(measured?.progress_per_s, 1, ' 块/s'))}
    <p class="note">目标 ≤ ${esc(run.start?.target_ms ?? '—')} ms，进度 ≥ ${fmt(goalValue, 0)} 块/s${goalValue === 1e9 ? '（故意设高）' : ''}</p>`;
}
function goalView() {
  const result = run.result;
  const counts = [
    ['采样', run.samples.length],
    ['策略切换', result?.switches],
    ['回滚', result?.rollbacks?.length],
    ['中断', result?.interruptions],
    ['恢复', result?.recoveries],
  ];
  const stats = `<section class="panel goal-stats"><h2>${icon('Activity')}任务结果</h2>${counts.map(([label, n]) => `<div>${label}<b>${esc(n ?? '—')} <small>次</small></b></div>`).join('')}${button('result', '结束记录', 'FileJson')}</section>`;
  const header = `<div class="card-head"><h2>${icon('GitBranch')}决策事件</h2><div class="inline">${select('filter', { all: '全部事件', switch: '策略切换', rollback: '仅回滚' }, state.filter, '筛选动作', 'ListFilter')}${button('reports', '应用上报', 'FileText', 'plain')}</div></div>`;
  const chart = `<section class="panel stage"><div class="split recovery"><div class="plot">${chartBox('goal')}</div><aside id="assessment"></aside></div>${player()}</section>`;
  if (state.page === 'timeline') {
    content.innerHTML =
      stats +
      `<section class="panel"><div class="split chronology"><div class="event-list">${header}<div id="event-groups"></div></div><aside id="detail"></aside></div>${player()}</section><section class="panel results goal-summary" id="assessment"></section>`;
  } else if (state.page === 'performance') {
    const available = run.samples.filter((e) => Number.isFinite(e.measured?.p99_ms));
    const rows = available
      .map(
        (e) =>
          `<tr><td><button class="link" data-t="${e.t}">${time(e.t, 6)}</button></td><td>${nameFor(e.measured.policy)}</td><td>${fmt(e.measured.p99_ms, 6)}</td><td>${fmt(e.measured.progress_per_s, 1)}</td><td>${status[e.measured.status] || '证据不足'}</td></tr>`,
      )
      .join('');
    content.innerHTML =
      chart +
      `<section class="panel results"><div class="card-head"><h2>应用反馈窗口</h2>${button('reports', '应用上报', 'FileText', 'plain')}</div>
    ${rows ? `<div class="scroll"><table><thead><tr><th>采样时刻</th><th>报告所属策略</th><th>应用 P99 (ms)</th><th>进度 (块/s)</th><th>目标</th></tr></thead><tbody>${rows}</tbody></table></div>` : missing}</section>`;
  } else {
    content.innerHTML =
      stats +
      chart +
      `<section class="panel trail">${header}<div id="event-groups"></div><div id="selected-event"></div></section>`;
  }
}
function comparisonBox(rows, key) {
  const timer = key === 'p99';
  const values = [state.base, state.arm].map((arm) => [arm, median(rows.map((r) => r[arm]?.[key]))]);
  const largest = Math.max(...values.map(([, v]) => v || 0));
  const unitLabel = timer ? 'ms' : '64 KiB 块/s';
  const title = timer ? '定时器唤醒迟发 P99' : '计算吞吐量';
  const titleNote = rows.length > 1 ? '中位数' : '';
  return `<section class="panel bars"><div class="card-head"><h2>${title}${titleNote}</h2><small>${unitLabel} · 越${timer ? '低' : '高'}越好</small></div>
    ${timer && !run.case[2] ? '<p class="empty">纯计算场景 · 不适用</p>' : values.map(([arm, v]) => `<div class="bar-row ${arm === state.arm ? 'emphasis' : ''}"><span>${armLabel(arm)}</span><div class="bar"><i style="width:${largest ? (100 * v) / largest : 0}%;background:${arm === state.arm ? '#3265ef' : arm === state.base ? '#00a596' : '#bbcae3'}"></i></div><b title="${v ?? '暂无数据'}">${fmt(v, timer ? (rows.length > 1 ? 3 : 6) : 1)}</b></div>`).join('')}</section>`;
}
function performance() {
  const all = state.scope === 'all';
  const pairs = Object.entries(scene.rounds).filter(([key]) => all || key === state.scope);
  const rows = pairs.map(([, r]) => r);
  const baselines = performanceArms.filter((arm) => scene.arms.includes(arm) && arm !== state.arm);
  if (!baselines.includes(state.base)) state.base = baselines[0];
  if (!state.base) {
    content.innerHTML = '<p class="empty">当前场景缺少 Linux 原生与自适应调度的配对记录，仍可在系统总览中回放已有方案。</p>';
    return;
  }
  const stats = compare(rows, state.arm, state.base);
  const timer = !!run.case[2];
  const options = Object.fromEntries(baselines.map((a) => [a, armLabel(a)]));
  const gain = (label, s, skip = false) =>
    `<div class="gain"><span>${label}</span><strong class="${skip || !s.count ? '' : s.median >= 0 ? 'good' : 'bad'}">${skip ? '不适用' : pct(s.median)}</strong><small>${skip ? '纯计算场景' : s.count ? `${pct(s.min)} 至 ${pct(s.max)}　·　胜出 ${s.wins}/${s.count}` : '基准缺失或分母为零'}</small></div>`;
  const totals = Object.values(batch.scenes)
    .filter(
      (g) =>
        g.arms.includes(state.arm) &&
        g.arms.includes(state.base) &&
        Object.values(g.rounds)[0][state.arm]?.case[2],
    )
    .flatMap((g) => Object.values(g.rounds));
  const overall = compare(totals, state.arm, state.base);
  const excluded = rows.length - (timer ? stats.pairs : stats.rate.count);
  const tableRow = (round, arm, sub = false) => {
    const row = scene.rounds[round];
    const a = row[arm],
      b = row[state.base];
    const delta = change(a, b, 'p99'),
      rate = change(a, b, 'rate');
    const value = (v, d) => (arm === 'native' ? '无 Agent' : fmt(v, d));
    return `<tr class="${sub ? 'secondary' : ''}"><td>${sub ? armLabel(arm) : button('row-' + round, `第 ${Number(round) + 1} 轮`, 'ChevronRight', 'row-link')}</td>
      <td>${timer ? fmt(a?.p99, 6) : '不适用'}</td><td>${fmt(a?.rate, 1)}</td><td>${value(a?.cpu, 2)}</td><td>${value(a?.peak, 2)}</td>
      <td class="${delta < 0 ? 'bad' : ''}">${timer ? pct(delta) : '不适用'}</td><td class="${rate < 0 ? 'bad' : ''}">${pct(rate)}</td>
      <td>${a?.raw || a?.events.length ? button(`file-${round}-${arm}`, '文件', '', 'link') + button(`replay-${round}-${arm}`, '回放', '', 'link') : '暂无数据'}</td></tr>`;
  };
  content.innerHTML = `<section class="panel summary"><div><h2>${icon('GitCompareArrows')}配对对照</h2><div class="inline">对照基准 ${select('base', options, state.base, '对照基准')}</div></div>
    ${gain('P99 降幅' + (all ? '中位数' : ''), stats.latency, !timer)}${gain('吞吐变化' + (all ? '中位数' : ''), stats.rate)}
    <div class="gain"><span>通过实验门槛</span><strong>${timer && stats.pairs ? `${stats.passed} / ${stats.pairs}` : timer ? '无法配对' : '不适用'}</strong><small>P99 降幅 ≥ 10%　吞吐变化 ≥ −3%</small></div></section>
    ${excluded ? `<p class="notice">指标缺失或分母为零，排除 ${excluded} 轮不完整配对。各指标按各自有效轮次统计。</p>` : ''}
    <div class="charts">${comparisonBox(rows, 'p99')}${comparisonBox(rows, 'rate')}</div>
    <section class="panel results"><div class="card-head"><h2>${icon('ChartColumn')}逐轮对照 <span class="muted">${armLabel(state.arm)} 相对 ${armLabel(state.base)}</span></h2>${button('formula', '计算依据', 'CircleHelp', 'plain')}</div>
    <div class="scroll"><table><thead><tr>${['轮次 / 方案', 'P99 (ms)', '吞吐 (块/s)', 'Agent CPU (%)', 'RSS (MiB)', 'P99 降幅', '吞吐变化', '操作'].map((k) => `<th>${k}</th>`).join('')}</tr></thead>
    ${pairs.map(([k]) => `<tbody>${tableRow(k, state.arm)}</tbody><tbody id="round-${k}" hidden>${scene.arms.map((arm) => tableRow(k, arm, true)).join('')}</tbody>`).join('')}</table></div>
    <div class="bottomline">所选环境下的定时任务 · 相对${armLabel(state.base)}，P99 胜出 ${overall.latency.wins}/${overall.latency.count} 对，${overall.passed}/${overall.pairs} 对通过门槛。${button('config', '数据来源', 'SlidersHorizontal', 'plain')}</div></section>`;
}
function updatePosition() {
  const seek = $('#seek');
  if (!seek) return;
  seek.value = state.cursor;
  seek.style.setProperty('--progress', `${(100 * state.cursor) / (run.duration || 1)}%`);
  $('#clock').textContent = time(state.cursor);
  const play = $('[data-do="play"]');
  if (play.title !== (playing ? '暂停' : '播放')) {
    play.title = playing ? '暂停' : '播放';
    play.setAttribute('aria-label', play.title);
    play.innerHTML = icon(playing ? 'Pause' : 'Play', 16);
  }
}
function updateCards() {
  const e = current();
  if ($('.metrics')) $('.metrics').innerHTML = metricRow();
  if ($('#decision')) $('#decision').innerHTML = aside();
  if ($('#event-groups')) $('#event-groups').innerHTML = groupsList();
  if ($('#detail')) $('#detail').innerHTML = detail(e);
  if ($('#assessment')) {
    $('#assessment').innerHTML = goalFacts();
    if ($('#selected-event'))
      $('#selected-event').innerHTML =
        `<div>${e ? `${time(e.t, 6)}　${reason(e)}` : reason(e)}</div>${e ? button('raw', '原始事件', 'Braces', 'link') : ''}`;
  }
}
function render() {
  if (!state.live && state.page === 'performance' && !isGoal() && scene &&
      !performanceArms.includes(state.arm)) {
    const arm = ['adaptive', 'native'].find((key) => scene.rounds[state.round]?.[key]);
    if (arm) {
      state.arm = arm;
      resetRun();
    }
  }
  header();
  if (state.live) {
    renderLive(monitor, state.page, liveFilter);
    return;
  }
  if (!archive) {
    content.innerHTML = `<p class="empty">${esc(archiveStatus)}</p>`;
    return;
  }
  if (state.page === 'library') {
    content.innerHTML = libraryView(archive);
    return;
  }
  if (!run) {
    content.innerHTML = missing;
    return;
  }
  if (isGoal()) goalView();
  else ({ overview, timeline, performance })[state.page]();
  updateCards();
  updatePosition();
  draw();
}
// 游标可在样本之间平滑移动；只有跨过样本边界或抵达终点时，才刷新离散指标卡片。
function seekTo(t) {
  const before = atIndex();
  state.cursor = Math.max(0, Math.min(t, run.duration));
  if (before !== atIndex() || state.cursor === run.duration) updateCards();
  updatePosition();
  draw();
}
function stop() {
  playing = false;
  cancelAnimationFrame(frame);
  updatePosition();
}
function advance(now) {
  const delta = ((now - last) / 1000) * state.speed;
  last = now;
  seekTo(state.cursor + (run.byIndex ? delta / (run.start?.interval_s || 0.1) : delta));
  if (state.cursor >= run.duration) stop();
  else frame = requestAnimationFrame(advance);
}
function playPause() {
  if (playing) return stop();
  if (state.cursor >= run.duration) seekTo(0);
  last = performanceNow();
  playing = true;
  updatePosition();
  frame = requestAnimationFrame(advance);
}
const performanceNow = () => window.performance.now();
function code(value) {
  return `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
}
function showDrawer(title, body, kind = '') {
  stop();
  drawer.dataset.kind = kind;
  drawer.innerHTML = `<div class="drawer-head"><h2 id="drawer-title">${title}</h2>${button('close', '', 'X', 'square', '关闭')}</div><div class="drawer-body">${body}</div>`;
  if (!drawer.open) drawer.showModal();
  drawer.scrollTop = 0;
}
function rawEvent() {
  if (isNative() || !run.samples.length) return fileView(run);
  const e = current() || run.start;
  if (!e) return showDrawer('原始事件', missing);
  const report =
    isGoal() && e.measured?.end_ns ? run.reports.find(([, v]) => v.end_ns === e.measured.end_ns) : null;
  showDrawer(
    '原始事件',
    `<p>${esc(sourcePath() + lineName())} · 第 ${e.line} 行</p>${code(e.raw)}
    ${report ? `<h3>对应应用报告 · reports.jsonl 第 ${report[0]} 行</h3>${code(report[1])}` : ''}
    ${!isGoal() ? button('file', '整轮原始记录', 'FileJson') : ''}`,
  );
}
function fileView(record) {
  showDrawer(
    '运行文件',
    `<p>${esc(sourcePath() + record.name)}.json</p>${record.raw ? code(record.raw) : missing}
    ${record.events.length ? `<details><summary>${esc(record.name)}.jsonl · ${record.events.length} 行</summary>${code(record.events.map(([, v]) => v))}</details>` : ''}`,
  );
}
function threads() {
  const trace = run.trace || [];
  const expected = run.case[0] + Number(!!run.case[2]);
  const ops = current()?.kernel_ops;
  const first = trace.findIndex(([, n, k]) => n === expected && k && (!ops || k === ops));
  const match = trace[first];
  showDrawer(
    '同轮线程回读',
    `<p>${esc(sourcePath() + run.name)}.json · trace</p>
    ${match ? `<div class="callout"><b>${match[1]} / ${expected} 个工作线程均已接管</b><p>${esc(match[2])} · 负载启动后 ${fmt(match[0] / 1e9, 6)} s</p></div>` : '<p>本轮没有匹配的全线程接管记录。</p>'}
    <p>负载轨以工作负载启动为零点，负数为准备期。决策时间以 Agent 启动为零点，两个时间轴独立。</p>
    ${run.seq ? subtitle('整轮加载序号', run.seq.join(' → ')) : ''}
    ${match ? button('jump-trace', '定位首次全量接管', 'ScanLine') : ''}
    <table><thead><tr><th>负载时间 (ns)</th><th>已接管</th><th>内核策略</th></tr></thead><tbody>${trace.map(([t, n, k], i) => `<tr ${i === first ? 'class="matched"' : ''}><td>${t}</td><td>${n}/${expected}</td><td>${esc(k) || 'Linux 默认'}</td></tr>`).join('')}</tbody></table>`,
  );
}
function config() {
  const src = isGoal() ? archive.batches.confirm : batch;
  const plan = src.plan,
    env = plan.env;
  const issues = (isGoal() ? run : batch).issues;
  const params = run?.case;
  const multiple = params && state.page === 'performance' && state.scope === 'all';
  const files = multiple
    ? Object.values(scene.rounds)
        .flatMap((row) => [row[state.arm]?.name, row[state.base]?.name])
        .filter(Boolean)
    : [];
  const rows = [
    ['数据来源', '历史回放 · ' + (isGoal() ? 'confirm/recheck' : state.batch)],
    ['操作系统', esc(src.system)],
    ['内核', esc(plan.host?.kernel)],
    ['归档主机', esc(env?.host)],
    ['工作负载绑定 CPU', esc((isGoal() ? run.start?.cpus : env?.cpus)?.join('、'))],
    ['运行名', multiple ? esc(armLabel(state.arm) + ' 对 ' + armLabel(state.base)) : esc(run?.name)],
  ];
  if (params)
    rows.push(
      ['计算进程', params[0]],
      ['测量时长', params[1] + ' s'],
      ['周期', params[2] ? params[2] + ' ms' : '纯计算'],
      ['启动定时前延迟', params[3] + ' ms'],
      ['轮次', multiple ? '全部 ' + Object.keys(scene.rounds).length + ' 轮' : Number(state.round) + 1],
      ['种子', esc(src.seed)],
      ['完成组数', `${esc(src.complete.count ?? '—')} / ${plan.order?.length ?? '—'}`],
    );
  showDrawer(
    '数据来源',
    `<h3>归档信息</h3>${rows.map((pair) => subtitle(...pair)).join('')}
    ${multiple ? codeText(files.map((file) => sourcePath() + file + '.json').join('\n')) : `<p>${esc(sourcePath() + (run ? (isGoal() ? 'agent.jsonl' : run.name + '.json') : 'plan.json'))}</p>`}
    ${params && !multiple && !isNative() ? `<p>${esc(sourcePath() + lineName())}</p>` : ''}
    <h3>完整性检查</h3>${issues.length ? issues.map((i) => `<p>${esc(i)}</p>`).join('') : '<p>导入检查通过，未发现缺失项。</p>'}
    <p>独立复核需从项目根目录运行以下命令，检查哈希、决策与原始测量值。</p>${codeText('python -X utf8 -B ' + pathBase + 'verify.py')}
    <details><summary>${isGoal() ? '目标计划' : '实验计划 · plan.json'}</summary>${code(isGoal() ? run.start?.raw : plan)}</details>
    ${isGoal() ? '' : `<details><summary>完成记录 · complete.json</summary>${code(src.complete)}</details>`}`,
  );
}
const codeText = (text) => `<pre>${esc(text)}</pre>`;
function formula() {
  showDrawer(
    '计算依据',
    `<h3>定时器唤醒迟发 P99</h3><p>每次唤醒减去计划时刻，保留重复唤醒的每个周期。按迟发量升序取最近秩 P99。时间为毫秒，i 从 1 开始。</p>
    ${codeText('wakes[i−1] / 1e6 − (delay + i × period)\n排序下标 = ceil(0.99 × N) − 1')}
    <h3>整轮吞吐与进程开销</h3><p>吞吐量为每秒 64 KiB 计算块数。Agent CPU 只统计控制器主进程，100% 代表一个逻辑核。整机和工作组占用分别由服务器探针与归档采样提供。</p>
    ${codeText('吞吐 = Σ blocks / case[1]\n单核占用 = 100 × Δcpu_ns / Δat\n峰值 RSS = after.peak_kib / 1024 MiB')}
    <h3>同轮配对</h3>${codeText('P99 降幅 = 100 × (1 − 当前 / 基准)\n吞吐变化 = 100 × (当前 / 基准 − 1)')}
    <p>先在同批次、同场景、同轮次内计算百分比，再取中位数。正值为严格改善。每个指标独立排除缺失值或零分母，通过门槛需要两个指标同时有效。</p>
    <h3>切换和加载</h3><p>运行中切换只计 action 为 switch 的事件。内核加载用 seq 结束值减起始值，包含固定策略在 ready 前的加载。</p>`,
  );
}
let monitor = { mode: 'loading' };
let fetching = false;
const hostLabel = (h) => [h.vendor, h.product].filter(Boolean).join(' · ') || h.host;
function updateHost() {
  if (!modeChosen && monitor.mode === 'offline' && state.live) {
    state.live = false;
    render();
  } else if (state.live) renderLive(monitor, state.page, liveFilter);
  if (drawer.open && drawer.dataset.kind === 'host') $('#live-body').innerHTML = hostBody();
}
function hostBody() {
  const h = monitor.host;
  if (!h)
    return `<p class="notice">${monitor.mode === 'offline' ? '已启用离线模式。通过 serve.py 指定 Linux 数据源即可读取服务器。' : monitor.mode === 'loading' ? '正在读取服务器…' : '暂时无法连接到服务器，历史回放可继续查看。'}</p>${button('refresh', '重新读取', 'RefreshCcw')}`;
  const archivedHost = (isGoal() ? archive?.batches.confirm : batch)?.plan.env?.host;
  const match = !archivedHost
    ? '未记录归档主机名'
    : h.host === archivedHost
      ? '与归档主机名一致'
      : '当前主机与归档不同';
  const rows = [
    ['主机名', h.host],
    ['厂商与机型', hostLabel(h)],
    ['操作系统', h.system],
    ['内核版本', h.kernel],
    ['架构', h.arch],
    ['CPU 型号', h.model],
    ['在线逻辑核', `${h.cpus} · CPU ${h.online}`],
    ['内存总量', unit(h.memory / 1048576, 2, ' GiB')],
    ['可用内存', unit(h.available / 1048576, 2, ' GiB')],
    ['sched_ext', h.state || '不可用'],
    ['当前调度器', h.ops || (h.state === 'disabled' ? 'Linux 默认' : '暂无数据')],
    ['加载序号', h.seq],
  ];
  return `<div class="live-head"><span><i class="live-dot"></i> ${match}</span>${button('refresh', '刷新', 'RefreshCcw', 'plain')}</div>
    <p>采集于 ${esc(new Date(h.timestamp).toLocaleString('zh-CN', { hour12: false }))} · 每秒更新</p>
    <h3>当前整机 CPU 占用</h3><div class="core-grid">${Object.entries(h.usage)
      .map(
        ([name, usage]) =>
          `<div>${name === 'cpu' ? '整机' : esc(name.toUpperCase())}<b>${unit(usage, 2, '%')}</b><div class="bar"><i style="width:${usage ?? 0}%"></i></div></div>`,
      )
      .join('')}</div>
    <h3>实时系统信息</h3>${rows.map(([k, v]) => subtitle(k, esc(v || '暂无数据'))).join('')}
    <h3>等待压力 · PSI some 近 10 秒</h3>${
      Object.entries(h.pressure)
        .map(([k, v]) => subtitle(esc(k.toUpperCase()), unit(v, 2, '%')))
        .join('') || missing
    }`;
}
const refreshStatus = document.createElement('div');
refreshStatus.className = 'refresh-status';
refreshStatus.setAttribute('role', 'status');
document.body.append(refreshStatus);
let manualRefresh = false, refreshTimer;

async function refreshHost(manual = false) {
  if (manual) {
    manualRefresh = true;
    clearTimeout(refreshTimer);
    refreshStatus.textContent = '正在刷新服务器…';
  }
  if (fetching) return;
  fetching = true;
  try {
    const r = await fetch('./api/host', { cache: 'no-store', signal: AbortSignal.timeout(16000) });
    monitor = r.ok ? await r.json() : { mode: r.status === 404 ? 'offline' : 'unavailable' };
  } catch {
    monitor = { mode: 'unavailable' };
  } finally {
    fetching = false;
    if (manualRefresh) {
      manualRefresh = false;
      refreshStatus.textContent = monitor.mode === 'online' && monitor.host
        ? '服务器数据已刷新' : '刷新失败，请检查服务器连接';
      refreshTimer = setTimeout(() => { refreshStatus.textContent = ''; }, 2200);
    }
    updateHost();
  }
}
function goRun(round, arm) {
  state.goal = null;
  state.round = round;
  state.arm = arm;
  if (state.scope !== 'all') state.scope = round;
  state.page = 'overview';
  resetRun();
  render();
  window.scrollTo(0, 0);
}
function command(action, element) {
  if (['history-analysis', 'replay-decision', 'rollback-demo'].includes(action) && !archive) {
    state.live = false;
    return navigate('overview');
  }
  if (action === 'live' || action === 'archive') {
    state.live = action === 'live';
    modeChosen = true;
    navigate(state.page);
    if (state.live) refreshHost();
    return;
  }
  if (action === 'rollback-demo') {
    state.live = false;
    state.goal = 'resume';
    resetRun();
    navigate('timeline');
    return;
  }
  if (action === 'history-analysis' || action === 'replay-decision') {
    Object.assign(state, {
      live: false,
      goal: null,
      batch: 'confirm',
      scene: '0',
      round: '0',
      arm: 'adaptive',
      base: 'native',
      scope: 'all',
    });
    resetRun();
    navigate(action === 'history-analysis' ? 'performance' : 'overview');
    return;
  }
  if (action === 'current-decision') {
    liveFilter = 'all';
    return navigate('timeline');
  }
  if (action === 'benchmark')
    return showDrawer('策略经验快照', priorDetail(archive.batches.confirm, 'confirm'));
  if (action === 'prior') return showDrawer('策略经验快照', priorDetail(batch, state.batch));
  if (action.startsWith('study-'))
    return showDrawer('学习与复用记录', studyDetail(archive.library, Number(action.slice(6))));
  if (action.startsWith('live-event-')) {
    const e = monitor.host?.agent?.events[Number(action.slice(11))];
    if (e) showDrawer('实时决策详情', liveEventDetail(e) + code(e));
    return;
  }
  if (action.startsWith('events-')) {
    liveFilter = action.slice(7);
    renderLive(monitor, state.page, liveFilter);
    return;
  }
  if (pages[action]) return navigate(action);
  if (action === 'play') return playPause();
  if (action === 'refresh') return refreshHost(true);
  if (action === 'close') return drawer.close();
  if (action === 'jump-trace') return $('.matched')?.scrollIntoView({ block: 'center' });
  if (action === 'host') {
    showDrawer('当前服务器', `<div id="live-body">${hostBody()}</div>`, 'host');
    return refreshHost();
  }
  if (action === 'config') return config();
  if (action === 'formula') return formula();
  if (action === 'raw') return rawEvent();
  if (action === 'threads') return threads();
  if (action === 'file') return fileView(run);
  if (action === 'compare') {
    state.scope = state.round;
    return navigate('performance');
  }
  if (action === 'reports')
    return showDrawer(
      '应用上报',
      `<p>${sourcePath()}reports.jsonl</p>${run.reports.length ? code(run.reports.map(([, r]) => r)) : '<p>暂无数据</p>'}`,
    );
  if (action === 'result')
    return showDrawer(
      '任务结束记录',
      `<p>${sourcePath()}agent.jsonl · 第 ${run.result?.line ?? '—'} 行</p>${run.result ? code(run.result.raw) : missing}`,
    );
  const [key, arg, arm] = action.split('-');
  if (key === 'file') return fileView(scene.rounds[arg][arm]);
  if (key === 'replay') return goRun(arg, arm);
  if (key === 'row') {
    const group = $('#round-' + arg);
    group.hidden = !group.hidden;
    element.classList.toggle('opened', !group.hidden);
    return;
  }
  if (key === 'expand') {
    if (state.expanded.has(+arg)) state.expanded.delete(+arg);
    else state.expanded.add(+arg);
    $('#event-groups').innerHTML = groupsList();
    return;
  }
  if (key === 'line') {
    state.visible[arg] = !state.visible[arg];
    if (!state.visible.some(Boolean)) state.visible[1 - arg] = true;
    document
      .querySelectorAll('.legend-key')
      .forEach((el, i) => el.classList.toggle('off', !state.visible[i]));
    draw();
    return;
  }
  if (action === 'load' || action === 'wake') {
    state.mode = action;
    $('.plot').innerHTML = chartBox(action);
    draw();
    return;
  }
  stop();
  if (action === 'restart') return seekTo(0);
  const times = run.groups.map((g) => run.samples[g.first].t);
  if (action === 'previous') seekTo(times.filter((t) => t < state.cursor - 0.000001).at(-1) ?? 0);
  if (action === 'next') seekTo(times.find((t) => t > state.cursor + 0.000001) ?? run.duration);
}
document.addEventListener('click', (event) => {
  const element = event.target.closest('[data-do],[data-t]');
  if (element) {
    event.preventDefault();
    if (element.dataset.t != null) {
      stop();
      seekTo(+element.dataset.t);
    } else command(element.dataset.do, element);
  }
  if (event.target.id === 'trend' && chart && run.samples.length) {
    stop();
    seekTo(nearestSample(event.offsetX).t);
  }
  if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
});
document.addEventListener('change', (event) => {
  const key = event.target.dataset.key;
  if (!key) return;
  const value = event.target.value;
  if (key === 'speed') {
    state.speed = Number(value);
    return;
  }
  if (key === 'zoom') {
    state.zoom = Number(value);
    draw();
    return;
  }
  if (key === 'workload') {
    const [group, id] = value.split('/');
    state.goal = group === 'goal' ? id : null;
    if (!state.goal) {
      state.batch = group;
      state.scene = id;
      const options = archive.batches[group].scenes[id];
      state.round = Object.keys(options.rounds)[0];
      state.arm = options.arms.includes('adaptive') ? 'adaptive' : options.arms.at(-1);
      state.base = 'native';
      state.scope = 'all';
    }
    resetRun();
    render();
    return;
  }
  state[key] = value;
  if (key === 'filter') {
    stop();
    const target = run.samples.find((e) => (value === 'rollback' ? e.rollback : e.action === value));
    if (target) seekTo(target.t);
    $('#event-groups').innerHTML = groupsList();
    return;
  }
  if (key === 'scope' || key === 'base') {
    if (key === 'scope' && value !== 'all' && state.round !== value) {
      state.round = value;
      resetRun();
    }
    render();
    return;
  }
  resetRun();
  render();
});
document.addEventListener('input', (event) => {
  if (event.target.id === 'seek') {
    const v = event.target.valueAsNumber;
    stop();
    seekTo(v);
  }
});
// 悬停详情取时间最近的真实样本，不把图上的连续位置解释为一次新的观测。
function nearestSample(x) {
  const t = chart.at(x);
  return run.samples.reduce((best, e) => (Math.abs(e.t - t) < Math.abs(best.t - t) ? e : best));
}
content.addEventListener('pointermove', (event) => {
  if (event.target.id !== 'trend' || !chart || !run.samples.length) return;
  hover = nearestSample(event.offsetX);
  const f = hover.sample.extras?.workload_features;
  const lines = isGoal()
    ? [hover.measured ? unit(hover.measured.p99_ms, 6, ' ms') : '报告缺失']
    : [
        `工作组 CPU　${percent(hover.sample.busy)}`,
        `CPU 等待　${percent(hover.sample.pressure)}`,
        `主动切换　${unit(f?.voluntary, 2, ' 次/s')}`,
      ];
  const tip = $('#tip');
  tip.hidden = false;
  tip.innerHTML = `<b>${time(hover.t, 6)} · ${summary(hover)}</b><br>${lines.join('<br>')}`;
  tip.style.left =
    Math.max(0, Math.min(event.target.clientWidth - tip.offsetWidth, event.offsetX + 18)) + 'px';
  draw();
});
content.addEventListener('pointerout', (event) => {
  if (event.target.id === 'trend') {
    hover = null;
    if ($('#tip')) $('#tip').hidden = true;
    draw();
  }
});
window.addEventListener('resize', () => {
  if (state.live) drawLive(monitor);
  else if (run) draw();
});
let liveFilter = 'all';
let modeChosen = false;
let archiveStatus = '正在读取本地归档…';
render();
refreshHost();
setInterval(() => {
  if (!document.hidden && state.live && monitor.mode !== 'offline') refreshHost();
}, 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.live) refreshHost();
});
loadArchive()
  .then((data) => {
    archive = data;
    resetRun();
    if (!state.live) render();
  })
  .catch((error) => {
    archiveStatus = '无法读取回放数据 · ' + error.message;
    if (!state.live) render();
  });
