import { fmt, colors, policies } from './data.js';

const blue = '#3167f2';
const violet = '#8b5ee9';
const teal = '#009e92';

// 位图尺寸按设备像素比放大，绘制坐标仍以 CSS 像素为单位，避免高分屏模糊或标记错位。
function surface(canvas) {
  const { width: w, height: h } = canvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(w * scale);
  canvas.height = Math.round(h * scale);
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.font = '12px "Segoe UI", Arial, sans-serif';
  return { ctx, w, h };
}

function stroke(ctx, points, color, width = 1, pattern = []) {
  ctx.beginPath();
  for (const [x, y] of points) ctx.lineTo(x, y);
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.setLineDash(pattern);
  ctx.stroke();
  ctx.setLineDash([]);
}

function area(ctx, points, bottom, color, top) {
  if (points.length < 2) return;
  const fill = ctx.createLinearGradient(0, top, 0, bottom);
  fill.addColorStop(0, color + '35');
  fill.addColorStop(1, color + '02');
  ctx.beginPath();
  ctx.moveTo(points[0][0], bottom);
  for (const [x, y] of points) ctx.lineTo(x, y);
  ctx.lineTo(points.at(-1)[0], bottom);
  ctx.fillStyle = fill;
  ctx.fill();
}

// Application windows use elapsed seconds, independently of the host polling clock.
export function windowPlot(canvas, points, key, target, switches) {
  const { ctx, w, h } = surface(canvas);
  const values = points.map(p => p[key]).filter(Number.isFinite);
  if (!values.length || w < 110) return;
  const left = 63, right = w - 12, top = 12, bottom = h - 24;
  const start = points[0].t, end = points.at(-1).t;
  const max = Math.max(...values, target || 0) * 1.12 || 1;
  const x = t => left + ((t - start) / (end - start || 1)) * (right - left);
  const y = v => bottom - (v / max) * (bottom - top);
  const color = ['qps', 'blocks_per_s', 'progress_per_s'].includes(key) ? teal : blue;
  ctx.fillStyle = '#687990';
  ctx.textAlign = 'right';
  for (let i = 0; i <= 3; i++) {
    const v = max * i / 3;
    stroke(ctx, [[left, y(v)], [right, y(v)]], '#e7ecf4');
    ctx.fillText(fmt(v, max < 1 ? 3 : max < 20 ? 2 : 0), left - 8, y(v) + 4);
  }
  ctx.textAlign = 'left';
  ctx.fillText(fmt(start, 2) + ' s', left, h - 4);
  ctx.textAlign = 'right';
  if (start !== end) ctx.fillText(fmt(end, 2) + ' s', right, h - 4);
  if (Number.isFinite(target))
    stroke(ctx, [[left, y(target)], [right, y(target)]], '#c36b18', 1.5, [5, 4]);
  for (const event of switches) {
    if (event.t >= start && event.t <= end)
      stroke(ctx, [[x(event.t), top], [x(event.t), bottom]], violet, 1.5, [3, 3]);
  }
  let line = [];
  function flush() {
    if (!line.length) return;
    area(ctx, line, bottom, color, top);
    stroke(ctx, line, color, 2);
    const [cx, cy] = line.at(-1);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(cx, cy, 3, 0, 2 * Math.PI);
    ctx.fill();
    line = [];
  }
  for (const p of points) {
    if (Number.isFinite(p[key])) line.push([x(p.t), y(p[key])]);
    else flush();
  }
  flush();
}

export function spark(canvas, points, key) {
  const { ctx, w, h } = surface(canvas);
  const nums = points
    .slice(-18)
    .map((e) => e.sample[key])
    .filter(Number.isFinite);
  if (nums.length < 2) return;
  const lo = Math.min(...nums),
    hi = Math.max(...nums);
  const pts = nums.map((v, i) => [
    2 + (i * (w - 4)) / (nums.length - 1),
    h - 5 - ((h - 10) * (v - lo)) / (hi - lo || 1),
  ]);
  const color = key === 'busy' ? blue : violet;
  area(ctx, pts, h, color, 0);
  stroke(ctx, pts, color, 1.8);
}

export function plot(canvas, run, cursor, zoom, mode, visibility, hover) {
  const { ctx, w, h } = surface(canvas);
  const left = 52,
    right = w - 19,
    top = 31,
    bottom = h - 36;
  const duration = run.duration || 1;
  const span = duration / zoom;
  const from = Math.max(0, Math.min(duration - span, cursor - span / 2));
  const to = from + span;
  const x = (t) => left + ((right - left) * (t - from)) / span;
  const samples = run.samples;
  let lines = [
    { value: (e) => 100 * e.sample.busy, color: blue },
    { value: (e) => 100 * e.sample.pressure, color: violet },
  ];
  if (mode === 'wake')
    lines = [{ value: (e) => e.sample.extras?.workload_features?.voluntary, color: teal }];
  if (mode === 'goal') lines = [{ value: (e) => e.measured?.p99_ms, color: blue }];
  const values = lines.flatMap((line) => samples.map(line.value)).filter(Number.isFinite);
  const percent = mode === 'load';
  const tight = percent && values.length && values.filter((v) => v >= 98).length / values.length > 0.86;
  const highest = Math.max(...values, 0.001);
  const step = mode === 'goal' ? Math.ceil((highest * 10) / 4) / 10 : Math.ceil(highest / 4);
  const ticks = tight
    ? [Math.min(97, Math.floor(Math.min(...values) / 5) * 5), 98, 98.5, 99, 99.5, 100]
    : percent
      ? [0, 25, 50, 75, 100]
      : [0, step, step * 2, step * 3, step * 4];
  // A labelled axis break reserves the bottom band for the cold-start sample.
  const split = tight && ticks[0] < 97;
  if (tight && !split) ticks[0] = 97.5;
  const y = (value) => {
    const ratio =
      split && value < 98
        ? (value - ticks[0]) / (98 - ticks[0])
        : tight
          ? 1 + (value - 98) * 2
          : (value / ticks.at(-1)) * 4;
    return bottom - (ratio * (bottom - top)) / (ticks.length - 1);
  };
  ctx.fillStyle = '#79869b';
  ctx.textAlign = 'right';
  for (const tick of ticks) {
    const yy = y(tick);
    stroke(
      ctx,
      [
        [left, yy],
        [right, yy],
      ],
      '#dfe6f1',
      1,
      [3, 4],
    );
    ctx.fillText(+tick.toFixed(3) + (percent ? '%' : ''), left - 10, yy + 4);
  }
  if (split) ctx.fillText('∕∕', left - 10, (y(98) + bottom) / 2 + 3);
  const intervals = w > 560 ? 10 : 5;
  ctx.textAlign = 'center';
  for (let i = 0; i <= intervals; i++) {
    const t = from + (span * i) / intervals;
    const label = run.byIndex
      ? '#' + Math.round(t)
      : (zoom === 1 && mode !== 'goal' ? (Math.round(t * 10) / 10).toFixed(1) : t.toFixed(2)) + 's';
    ctx.fillText(label, x(t), h - 9);
  }
  ctx.save();
  ctx.beginPath();
  ctx.rect(left - 1, 0, right - left + 2, bottom + 3);
  ctx.clip();
  if (mode === 'goal') {
    for (let i = 0; i < samples.length; i++) {
      const e = samples[i];
      if (e.measured) continue;
      const start = ((samples[i - 1]?.t ?? 0) + e.t) / 2;
      const end = (e.t + (samples[i + 1]?.t ?? duration)) / 2;
      ctx.fillStyle = '#a1aec738';
      ctx.fillRect(x(start), top, x(end) - x(start), bottom - top);
    }
  }
  for (const [index, line] of lines.entries()) {
    if (percent && !visibility[index]) continue;
    let pts = [];
    function paint() {
      if (!pts.length) return;
      if (!index) area(ctx, pts, bottom, line.color, top);
      stroke(ctx, pts, line.color, 2, index ? [5, 4] : []);
      pts = [];
    }
    samples.forEach((e, i) => {
      if (samples[i - 1] && samples[i - 1].line + 1 !== e.line) paint();
      const value = line.value(e);
      if (Number.isFinite(value)) pts.push([x(e.t), y(value)]);
      else paint();
    });
    paint();
  }
  for (const e of run.switches) {
    const color = e.rollback ? colors.warn : colors[e.active];
    stroke(
      ctx,
      [
        [x(e.t), top],
        [x(e.t), bottom],
      ],
      color,
      1.4,
      [3, 3],
    );
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(x(e.t), bottom, 4, 0, 2 * Math.PI);
    ctx.fill();
  }
  ctx.restore();
  const current = [...samples].reverse().find((e) => e.t <= cursor);
  const focus = hover || current;
  const xx = x(hover?.t ?? cursor);
  if (hover)
    stroke(
      ctx,
      [
        [x(cursor), top],
        [x(cursor), bottom],
      ],
      '#8795a9',
      1,
      [4, 4],
    );
  stroke(
    ctx,
    [
      [xx, top - 6],
      [xx, bottom],
    ],
    '#3656a3',
    1.3,
    [4, 3],
  );
  if (focus) {
    lines.forEach((line, i) => {
      const value = line.value(focus);
      if (!Number.isFinite(value) || (percent && !visibility[i])) return;
      ctx.beginPath();
      ctx.arc(xx, y(value), 4.7, 0, 2 * Math.PI);
      ctx.fillStyle = line.color;
      ctx.fill();
      ctx.strokeStyle = 'white';
      ctx.lineWidth = 2;
      ctx.stroke();
    });
  }
  const pos = Math.min(right - 33, Math.max(left + 33, xx));
  ctx.fillStyle = '#233653';
  ctx.beginPath();
  ctx.roundRect(pos - 34, 0, 68, 23, 5);
  ctx.fill();
  ctx.fillStyle = '#fff';
  ctx.font = '600 12px Arial';
  ctx.fillText(
    run.byIndex ? '#' + Math.floor(hover?.t ?? cursor) : fmt(hover?.t ?? cursor, 3) + ' s',
    pos,
    16,
  );
  return {
    from,
    to,
    left,
    right,
    split,
    at: (local) => from + Math.max(0, Math.min(1, (local - left) / (right - left))) * span,
  };
}

// Use server sample times so a hidden tab or failed connection leaves a real gap.
export const LIVE_TICK_MS = 2000;

export function resourcePlot(canvas, series, minutes, pinnedEnd = null, detail = false) {
  const { ctx, w, h } = surface(canvas);
  if (!series.length || w <= 68) return;
  const left = 43,
    right = w - 25,
    top = 15,
    bottom = h - 30;
  // Pan a viewport over the history rather than allocating a 450-tick canvas.
  const latest = series.at(-1).time;
  const history = minutes * 60000;
  const capacity = Math.max(1, Math.floor((right - left) / 64));
  const cells = detail
    ? Math.min(history / LIVE_TICK_MS, capacity)
    : [15, 12, 10, 6, 5, 4, 3, 2, 1].find(n => n <= capacity);
  const duration = detail ? cells * LIVE_TICK_MS : history;
  const earliest = latest - history;
  const end = Math.min(latest, Math.max(earliest + duration, pinnedEnd ?? latest));
  const start = end - duration;
  // Include adjacent samples to draw the line through both viewport edges.
  const first = series.findIndex(p => p.time >= start);
  const after = series.findIndex(p => p.time > end);
  const points = series.slice(Math.max(0, first - 1), after < 0 ? series.length : after + 1);
  const x = (t) => left + ((t - start) / (end - start)) * (right - left);
  const y = (v) => bottom - (v / 100) * (bottom - top);
  ctx.fillStyle = '#6c7f9b';
  ctx.textAlign = 'right';
  for (const value of [0, 25, 50, 75, 100]) {
    stroke(
      ctx,
      [
        [left, y(value)],
        [right, y(value)],
      ],
      '#dce5f1',
      1,
      [3, 4],
    );
    ctx.fillText(value + '%', left - 9, y(value) + 4);
  }
  ctx.textAlign = 'center';
  for (let i = 0; i <= cells; i++) {
    const time = end - i * duration / cells;
    const px = x(time);
    ctx.fillStyle = '#657b99';
    ctx.fillRect(px - 0.5, bottom + 2, 1, 7);
    const date = new Date(time);
    const label = [date.getMinutes(), date.getSeconds()].map(n => String(n).padStart(2, '0')).join(':');
    ctx.fillText(label, px, bottom + 24);
  }
  ctx.save();
  ctx.beginPath();
  ctx.rect(left - 3, top - 3, right - left + 6, bottom - top + 6);
  ctx.clip();
  for (const [field, color] of [
    ['memory', violet],
    ['cpu', blue],
  ]) {
    let segment = [];
    const flush = () => {
      area(ctx, segment, bottom, color, top);
      stroke(ctx, segment, color, 2.3);
      const markers = segment.length * 4 > right - left ? segment.slice(-1) : segment;
      for (const [cx, cy] of markers) {
        ctx.beginPath();
        ctx.arc(cx, cy, segment.length > 20 ? 1.4 : 2.6, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      }
      segment = [];
    };
    let last;
    for (const point of points) {
      if (point.time - last > 19000 || !Number.isFinite(point[field])) flush();
      if (Number.isFinite(point[field])) segment.push([x(point.time), y(point[field])]);
      last = point.time;
    }
    flush();
  }
  ctx.restore();
  const visible = points.filter(p => p.time >= start && p.time <= end);
  return {
    start, end, earliest, latest, duration,
    lookup(offset) {
      const point = visible.reduce((a, b) =>
        !a || Math.abs(x(b.time) - offset) < Math.abs(x(a.time) - offset) ? b : a, null);
      return point && Math.abs(x(point.time) - offset) <= 40 ? point : null;
    },
  };
}
