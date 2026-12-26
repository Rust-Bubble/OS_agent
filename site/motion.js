// Decorative signal illustrations, independent of the benchmark observations.
const waves = [...document.querySelectorAll('.proof a')].map(item => {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 130 70');
  svg.setAttribute('aria-hidden','true');
  for (let n = 0; n < 16; n++) {
    const line = document.createElementNS(svg.namespaceURI,'path');
    line.setAttribute('stroke-width','.85');
    line.setAttribute('opacity',.94 - n*.05);
    svg.append(line);
  }
  item.append(svg);
  return [...svg.children];
});
let lastWave = -Infinity;
function drawWaves(time) {
  if(time-lastWave<65) return;
  lastWave = time;
  waves.forEach((lines,index) => {
    const drift = time*2*Math.PI/(32000+index*4000);
    lines.forEach((line,n) => {
      let path = '';
      for(let x = 0; x <= 130; x+=2) {
        const t = x/130;
        const phase = 7*t+index*1.6+n*.12;
        const y = 26+n*1.5 + Math.sin(t*Math.PI)*(14*Math.sin(phase-drift)+7*Math.sin(phase*2.4-drift*2));
        path += (x ? 'L' : 'M') + x + ' ' + y.toFixed(2);
      }
      line.setAttribute('d',path);
    });
  });
}
let wavesVisible = true;
new IntersectionObserver(([entry]) => {
  wavesVisible = entry.isIntersecting;
  if(wavesVisible) drawWaves(elapsed);
}).observe(document.querySelector('.proof svg'));

const art = document.querySelector('.art');
const canvas = art.querySelector('canvas');
const ctx = canvas.getContext('2d');
const pause = document.getElementById('motion');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
let paused = reduced.matches;
let visible = true;
let frameId, lastTime, elapsed = reduced.matches ? 4200 : 0;
const blue = '#2fcaff', gold = '#ff8b22';

// Coordinates follow the etched paths in the 944 × 704 artwork.
function route(d, color, period, count) {
  const path = document.createElementNS('http://www.w3.org/2000/svg','path');
  path.setAttribute('d',d);
  const length = path.getTotalLength();
  const points = [];
  for (let i=0; i<length; i+=2) points.push(path.getPointAtLength(i));
  return {points,color,period,count};
}
const trails = [
  route('M450 218 Q110 220 110 329 Q110 381 268 408', blue, 3900, 2),
  route('M696 402 C788 378 701 339 741 296 Q772 229 951 182',gold,3300,2),
  route('M129 486 C166 700 840 671 843 449 C844 376 769 338 707 321',blue,5300,3),
];
function glowSprite(color) {
  const sprite = document.createElement('canvas');
  sprite.width = sprite.height = 48;
  const brush = sprite.getContext('2d');
  const gradient = brush.createRadialGradient(24,24,0,24,24,24);
  gradient.addColorStop(0,'white');
  gradient.addColorStop(.1,color);
  gradient.addColorStop(.35,color+'55');
  gradient.addColorStop(1,color+'00');
  brush.fillStyle = gradient;
  brush.fillRect(0,0,48,48);
  return sprite;
}
const glow = {[gold]:glowSprite(gold),[blue]:glowSprite(blue)};

// Match the 640 × 760 wireframe. The neck is at (320, 380) and the
// receiving pile starts at (320, 570), also marked by .hourglass i.
const glass = document.querySelector('.hourglass');
const sandCtx = glass.querySelector('canvas').getContext('2d');
const wires = document.querySelector('.connections');
const channels = [...wires.querySelectorAll('g')];
const grains = Array.from({length:190}, () => ({
  phase:Math.random(), spread:Math.random()*2-1,
  size:1.1+Math.random()*1.7, rate:.8+Math.random()*.4
}));
function drawSand(time) {
  const c = sandCtx;
  c.clearRect(0,0,640,760);
  c.fillStyle = '#78caff';
  for(const grain of grains) {
    const t = (grain.phase + time*grain.rate/3400)%1;
    let x, y, alpha;
    if(t < .5) {
      // Funnel the top layer towards the neck.
      const u = t*2;
      x = 320 + grain.spread*(6+151*(1-u)**1.7);
      y = 246 + 134*u**1.3;
      alpha = Math.min(1,u*9)*(.17+.4*u);
    } else if(t < .74) {
      const u = (t-.5)/.24;
      x = 320 + grain.spread*(6+4*u);
      y = 380 + 190*(u*.32+u*u*.68);
      alpha = .72;
    } else {
      // Scatter down the two sides of the lower cone.
      const u = (t-.74)/.26;
      x = 320 + Math.sign(grain.spread)*u*(88+Math.abs(grain.spread)*94);
      y = 570 + u*(96+Math.abs(grain.spread)*12);
      alpha = .55*(1-u);
    }
    c.globalAlpha = alpha;
    c.fillRect(x,y,grain.size,grain.size*(t>.5 && t<.74 ? 1.65 : 1));
  }
  c.globalAlpha = .5;
  c.drawImage(glow[blue],299,359,42,42);
  c.drawImage(glow[blue],286,536,68,68);
}

// Project the fixed sand pile and the scrolling CPU into the hero SVG.
let wireOpacity = 1;
function updateOpacity(time) {
  const strength = .29+.71*(.5+.5*Math.cos(time*Math.PI/4800-1));
  // Keep moving grains subdued behind the long-form sections.
  glass.style.opacity = strength*(.58+.42*wireOpacity);
  wires.style.opacity = wireOpacity*strength;
}
function positionWires() {
  const bounds = wires.getBoundingClientRect();
  wireOpacity = Math.max(0, 1 - scrollY / (bounds.height*.38));
  updateOpacity(elapsed);
  if(!wireOpacity) return;
  const source = glass.querySelector('i').getBoundingClientRect();
  const cpu = art.getBoundingClientRect();
  const stacked = getComputedStyle(art).position === 'relative';
  const x = source.left - bounds.left, y = source.top - bounds.top;
  const scale = cpu.width/944;
  const left = cpu.left - bounds.left, top = cpu.top - bounds.top;
  channels.forEach((group,i) => {
    let d;
    if(stacked) {
      const side = i === 0 ? -1 : 1;
      const edge = left + (479+side*361)*scale;
      const end = left + (479+side*116)*scale;
      const mid = top+225*scale;
      d = `M${x} ${y} C${edge} ${y} ${edge} ${y} ${edge} ${mid}
        S${end} ${mid+110*scale} ${end} ${top+424*scale}`;
    } else {
      const end = left + (i ? 479 : 363)*scale;
      const h = top + (i ? 478 : 419)*scale;
      const bend = (end-x)*.54;
      d = `M${x} ${y} C${x+bend} ${y+(i?95:-14)*scale} ${end-bend} ${h} ${end} ${h}`;
    }
    for(const path of group.children) path.setAttribute('d',d);
  });
}
window.addEventListener('scroll', positionWires, {passive:true});
window.addEventListener('resize', positionWires);
const layout = new ResizeObserver(positionWires);
[wires, glass, art].forEach(element => layout.observe(element));

function background(time) {
  updateOpacity(time);
  drawSand(time);
  if(!wireOpacity) return;
  channels.forEach((group,i) => {
    group.lastElementChild.style.strokeDashoffset = -(time/(i?44:36))%50;
  });
}
function spark(x,y,size,color,alpha) {
  ctx.globalAlpha = alpha;
  ctx.drawImage(glow[color],x-size/2,y-size/2,size,size);
}
const dust = Array.from({length:145}, () => ({
  x:Math.random()*944, y:Math.random()*575, speed:.009+Math.random()*.022,
  phase:Math.random()*Math.PI*2, size:3+Math.random()*8
}));
// Four die centers in the original illustration.
const cores = [[479,381],[363,437],[593,437],[479,493]];
function drawCores(time) {
  ctx.strokeStyle = blue;
  ctx.lineWidth = 4;
  for (const [index,[x,y]] of cores.entries()) {
    const phase = time/310 + index * 1.8;
    const pulse = Math.sin(phase) * .5 + .5;
    spark(x,y-15,125,blue,.28 + pulse * .32);
    for (let i=-2;i<=2;i++) {
      const pos = x + i*11;
      const top = y - 12 - (1 + Math.cos(phase + i*1.7)) * 16;
      ctx.globalAlpha = .48;
      ctx.beginPath();
      ctx.moveTo(pos,y);
      ctx.lineTo(pos,top);
      ctx.stroke();
      spark(pos,top,14,blue,.8);
    }
  }
}
// Synthetic samples for the scheduling diagram. Each spike represents a wakeup.
const trace = document.querySelector('.trace');
const waveform = trace.querySelector('path');
const tip = trace.querySelector('circle');
let traceVisible = false;
function drawTrace(time) {
  const end = 473;
  const scroll = time*.102;
  const phase = scroll%92;
  const cycle = Math.floor(scroll/92);
  let path = 'M-92 71';
  let x = -92, y = 71;
  for(let i=0;i<7;i++){
    const peak = 21+10*Math.sin((cycle+i)*2.3);
    for(const [dx,level] of [[0,71],[9,70],[16,73],[35,71],[40,61],[45,78],
                             [51,peak],[57,91],[64,71],[71,68],[76,71],[92,71]]){
      const next = i*92+dx-phase;
      if(next>end){
        const sample = y+(level-y)*(end-x)/(next-x);
        waveform.setAttribute('d',path+'L'+end+' '+sample);
        tip.setAttribute('cx',end);
        tip.setAttribute('cy',sample);
        return;
      }
      x = next;
      y = level;
      path += 'L'+x.toFixed(2)+' '+y;
    }
  }
}
new IntersectionObserver(([entry]) => {
  traceVisible = entry.isIntersecting;
  if(traceVisible) drawTrace(elapsed);
}).observe(trace);

function paint(time) {
  background(time);
  if(wavesVisible) drawWaves(time);
  if(traceVisible) drawTrace(time);
  if(!visible) return;
  ctx.clearRect(0,0,944,704);
  drawGlassBackdrop(ctx);
  ctx.globalCompositeOperation = 'lighter';
  drawCores(time);
  for (const p of dust) {
    const angle = time*.001 + p.phase;
    const y = 600 - ((p.y + time*p.speed)%575);
    const x = p.x + Math.sin(angle)*9;
    const opacity = (.48 + Math.cos(angle)*.35)*Math.min(1,(600-y)/85,(y-25)/55,x/90,(944-x)/65);
    spark(x,y,p.size,x>672?gold:blue,Math.max(0,opacity));
  }
  for (const {points,color,period,count} of trails) {
    for(let n=0; n<count; n++) {
      const t = (time/period + n/count)%1;
      const head = Math.floor(t*points.length);
      const alpha = Math.min(1,t*12,(1-t)*12);
      const {x,y} = points[head];
      spark(x,y,29,color,alpha);
      for(let i=0; i<Math.min(32,head);i++){
        const pos = points[head-i];
        spark(pos.x,pos.y,9,color,Math.min(1,alpha*(1-i/32)*.75));
      }
    }
  }
  drawHourglass(time);
  spark(479,347,88+16*Math.cos(time/420),blue,.6);
}
function frame(now) {
  if(!visible && !traceVisible && now-lastTime<32) {
    frameId = requestAnimationFrame(frame);
    return;
  }
  elapsed += Math.max(0, Math.min(50, now-lastTime));
  lastTime = now;
  paint(elapsed);
  frameId = requestAnimationFrame(frame);
}
function syncMotion() {
  cancelAnimationFrame(frameId);
  document.documentElement.classList.toggle('paused', paused);
  pause.title = paused ? '播放动效' : '暂停动效';
  pause.setAttribute('aria-label', pause.title);
  pause.querySelector('path').setAttribute('d',paused?'M6 4l9 6-9 6Z':'M7 5v10M13 5v10');
  lastTime = performance.now();
  if(!paused && !document.hidden) frameId = requestAnimationFrame(frame);
}
new ResizeObserver(() => {
  const ratio = Math.min(2,Math.max(1.5,devicePixelRatio)) * canvas.clientWidth/944;
  canvas.width = Math.round(944*ratio);
  canvas.height = Math.round(704*ratio);
  ctx.scale(ratio,ratio);
  paint(elapsed);
}).observe(canvas);
new IntersectionObserver(([entry]) => {
  visible = entry.isIntersecting;
  syncMotion();
}).observe(canvas);
document.addEventListener('visibilitychange',syncMotion);
pause.onclick = () => { paused = !paused; syncMotion(); };
reduced.onchange = () => { paused = reduced.matches; syncMotion(); };
syncMotion();

