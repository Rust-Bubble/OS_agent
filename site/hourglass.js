// Restore the dark space behind the moving glass, including the blue orbit
// and the CPU's light beam. The original artwork stays unchanged on disk.
// 单独绘制沙漏背后的装饰背景，动画不修改原始图片，也不代表采集到的调度数据。
const drawGlassBackdrop = (() => {
  const backdrop = document.createElement('canvas');
  backdrop.width = 260;
  backdrop.height = 322;
  const ctx = backdrop.getContext('2d');
  ctx.translate(-349,0);
  const sky = ctx.createLinearGradient(0,51,0,329);
  sky.addColorStop(0,'#01030b');
  sky.addColorStop(.5,'#01071b');
  sky.addColorStop(1,'#010b21');
  ctx.fillStyle = sky;
  ctx.fillRect(349,0,260,322);
  ctx.strokeStyle = '#041a44';
  ctx.lineWidth = 5;
  ctx.beginPath();
  ctx.moveTo(349,224);
  ctx.quadraticCurveTo(471,211,609,226);
  ctx.stroke();
  const beam = ctx.createLinearGradient(0,246,0,324);
  beam.addColorStop(0,'#0077ff00');
  beam.addColorStop(1,'#008bffbb');
  ctx.fillStyle = beam;
  ctx.fillRect(473,246,12,80);
  ctx.strokeStyle = '#2e547577';
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  ctx.moveTo(421,306);
  ctx.lineTo(479,325);
  ctx.lineTo(537,306);
  ctx.stroke();
  ctx.globalCompositeOperation = 'destination-in';
  const sides = ctx.createLinearGradient(349,0,609,0);
  const ends = ctx.createLinearGradient(0,0,0,322);
  for(const fade of [sides,ends]){
    fade.addColorStop(0,'transparent');
    fade.addColorStop(1,'transparent');
  }
  sides.addColorStop(.21,'black');
  sides.addColorStop(.79,'black');
  ends.addColorStop(.16,'black');
  ends.addColorStop(.98,'black');
  for(const fade of [sides,ends]){
    ctx.fillStyle = fade;
    ctx.fillRect(349,0,260,322);
  }
  return target => {
    target.globalAlpha = 1;
    target.globalCompositeOperation = 'source-over';
    target.drawImage(backdrop,349,0);
    spark(479,325,115,blue,.76);
  };
})();

const drawHourglass = (() => {
  const chamber = new Path2D(
    'M-52 -99 C-73 -37 -6 -29 -6 0 C-6 29 -73 37 -52 99 ' +
    'Q0 113 52 99 C73 37 6 29 6 0 C6 -29 73 -37 52 -99 Q0 -113 -52 -99Z'
  );

  // Horizontal slices from the neck up. The volume unit omits π on both
  // sides. This makes the upper level fall faster near the narrow throat.
  const widths = [3,5,11,20,31,41,48,52,53,53];
  const slices = [0];
  function radius(h) {
    const i = Math.min(widths.length-2,Math.floor(h/8));
    return widths[i]+(widths[i+1]-widths[i])*(h/8-i);
  }
  for(let h=1;h<=72;h++) slices.push(slices[h-1]+radius(h-.5)**2);
  const total = slices[72];
  function topHeight(volume) {
    const i = slices.findIndex(v => v>=volume);
    if(i<=0) return i===0 ? 0 : 72;
    return i-1+(volume-slices[i-1])/(slices[i]-slices[i-1]);
  }

  // The pile expands radially until it reaches the wall. From there the
  // conical top rides on a rising cylindrical layer.
  function levels(ms) {
    const drain = 10000, fall = 380, turnStart = 10600, period = 12400;
    const t = (ms+450)%period;
    const turn = Math.max(0,(t-turnStart)/(period-turnStart));
    const angle = Math.PI*(.5-.5*Math.cos(turn*Math.PI));
    const upper = Math.max(0,1-t/drain);
    const lower = Math.max(0,Math.min(1,(t-fall)/drain));
    const slope = .52;
    const r = Math.min(50,Math.cbrt(3*lower*total/slope));
    const base = 91-Math.max(0,lower*total/2500-50*slope/3);
    return {t,drain,fall,h:topHeight(upper*total),r,base,apex:base-r*slope,angle,turn};
  }

  // Reuse the same grain texture throughout a cycle so the sand doesn't flicker.
  const flecks = Array.from({length:820},()=>({
    x:Math.random()*108-54, y:Math.random()*104,
    size:.35+Math.random()*.85, alpha:.2+Math.random()*.65
  }));
  function sandBody(path,top,bottom,upper,turn=0) {
    ctx.save();
    ctx.clip(path);
    const rotation = Math.PI*turn;
    const reach = 50*Math.sin(rotation);
    const gradient = ctx.createLinearGradient(-reach,top*(1-turn)+72*turn,
      reach,bottom*(1-turn));
    gradient.addColorStop(0,'#00baff');
    gradient.addColorStop(.25,'#0059fb');
    gradient.addColorStop(.72,'#052081');
    gradient.addColorStop(1,'#009cff');
    ctx.fillStyle = gradient;
    ctx.fillRect(-58,-104,116,208);
    ctx.fillStyle = '#83eaff';
    for(const p of flecks){
      const y = upper ? -p.y : p.y;
      ctx.globalAlpha = p.alpha;
      ctx.fillRect(upper ? -p.x : p.x,y,p.size,p.size);
    }
    ctx.restore();
  }

  function surface(y,r,depth,apex) {
    const gradient = ctx.createRadialGradient(0,y,0,0,y,r);
    gradient.addColorStop(0,'#37ddffce');
    gradient.addColorStop(.55,'#0534ebac');
    gradient.addColorStop(.9,'#007affaa');
    gradient.addColorStop(1,'#97ffffdf');
    ctx.fillStyle = gradient;
    ctx.strokeStyle = '#50dfff';
    ctx.lineWidth = .9;
    ctx.beginPath();
    ctx.ellipse(0,y,r,depth,0,0,Math.PI);
    ctx.stroke();
    if(apex !== undefined) {
      ctx.lineTo(0,apex);
      ctx.lineTo(r,y);
    } else {
      ctx.ellipse(0,y,r,depth,0,Math.PI,2*Math.PI);
    }
    ctx.fill();
  }

  function stream({t,drain,fall,apex}) {
    if(t>drain+fall) return;
    ctx.fillStyle = '#c5f9ff';
    for(let i=0;i<70;i++){
      const u = (t/fall+i/70)%1;
      const released = t-u*fall;
      if(released<0 || released>drain) continue;
      const y = apex*(.18*u+.82*u*u);
      const x = Math.sin(i*27.6)*(.7+u*1.8);
      ctx.globalAlpha = .35+.6*flecks[i].alpha;
      ctx.fillRect(x-.6,y,1.2,1.4+u*1.6);
    }
    if(t>=fall && t<drain+fall) {
      spark(0,apex,35,blue,.95);
      for(let i=0;i<20;i++){
        const u = (t/520+i/20)%1;
        const x = (i%2?-1:1)*u*22;
        ctx.globalAlpha = 1-u;
        ctx.fillRect(x,apex+Math.abs(x)*.52-14*u*(1-u),1.2,1.2);
      }
    }
  }


  // Integrate circular segments along the bulb axis to find the horizontal
  // free surface that holds the same volume at each tilt angle.
  function gravityLevel(sin,cos) {
    let low = -115, high = 115;
    for(let step=0;step<12;step++){
      const level = (low+high)/2;
      let volume = 0;
      for(let y=.5;y<91;y++){
        const r = radius(y);
        const u = Math.max(-1,Math.min(1,(level-y*cos)/(r*sin)));
        volume += r*r*(Math.acos(u)-u*Math.sqrt(1-u*u))/Math.PI;
      }
      if(volume>total) low=level;
      else high=level;
    }
    return (low+high)/2;
  }

  function tipSand({angle,turn,base,apex,r}) {
    const sin = Math.sin(angle), cos = Math.cos(angle);
    const level = gravityLevel(sin,cos);
    // Let the resting cone settle as the glass inclines, then slide along
    // the wall. During the turn the filled bulb stays on local +Y.
    const settle = Math.min(1,turn*4);
    const edge = level+(1-settle)*(base-level);
    ctx.save();
    ctx.beginPath();
    const floor = 91+settle*12;
    const width = 50+settle*8;
    ctx.moveTo(-width,0);
    ctx.lineTo(width,0);
    ctx.ellipse(0,floor,width,9,0,0,Math.PI);
    ctx.closePath();
    ctx.clip();
    const body = new Path2D();
    const ridge = new Path2D();
    for(let x=-140;x<=140;x+=2){
      const offset = Math.max(0,1-Math.abs(x)/r)*(base-apex)*(1-settle);
      const y = edge-offset;
      const px = x*cos+y*sin, py = -x*sin+y*cos;
      body.lineTo(px,py);
      ridge.lineTo(px,py);
    }
    body.lineTo(140*cos+150*sin,-140*sin+150*cos);
    body.lineTo(-140*cos+150*sin,140*sin+150*cos);
    body.closePath();
    sandBody(body,apex,100,false,turn);
    ctx.save();
    ctx.rotate(-angle);
    if(turn<.25) surface(edge,r,r*.18*(1-settle),edge-(base-apex)*(1-settle));
    if(turn>.75) surface(edge,53,53*.21*(turn-.75)*4);
    ctx.restore();
    ctx.strokeStyle = 'rgba(84,225,255,'+Math.sin(Math.PI*turn)+')';
    ctx.lineWidth = 1.5;
    ctx.stroke(ridge);
    ctx.restore();
  }

  function metalGradient(facing) {
    const g = ctx.createLinearGradient(-68*facing,0,68*facing,0);
    for(const [stop,color] of [[0,'#050b18'],[.04,'#fbe4be'],[.08,'#4e3e32'],
      [.18,'#1c2736'],[.24,'#b79d80'],[.29,'#3a4049'],[.47,'#071323'],
      [.76,'#0a2446'],[.9,'#146db8'],[.96,'#bbecff'],[1,'#061527']]){
      g.addColorStop(stop,color);
    }
    return g;
  }

  // The circular ends project to ellipses. At the midpoint they are
  // edge-on, then the opposite cap comes into view.
  function cap(side,cos,back) {
    ctx.save();
    ctx.scale(1,side);
    const facing = cos<0 ? -1 : 1;
    const depth = Math.max(.1,Math.abs(cos)*16);
    const near = side*facing>0;
    const metal = metalGradient(facing);
    const arc = (y,r) => {
      ctx.beginPath();
      ctx.ellipse(0,y,r,depth*r/68,0,near?0:Math.PI,near?Math.PI:2*Math.PI);
    };
    if(back) {
      ctx.fillStyle = metal;
      ctx.beginPath();
      ctx.ellipse(0,100,67,depth,0,0,Math.PI*2);
      ctx.fill();
      ctx.restore();
      return;
    }
    // Stack lathed rings along the axis with the highlights in world space.
    ctx.fillStyle = '#070e1d';
    ctx.beginPath();
    ctx.ellipse(0,99,67,depth,0,near?0:Math.PI,near?Math.PI:2*Math.PI);
    ctx.lineTo(near?-67:67,118);
    ctx.ellipse(0,118,67,depth,0,near?Math.PI:2*Math.PI,near?0:Math.PI,true);
    ctx.fill();
    ctx.strokeStyle = '#e5edff77';
    ctx.lineWidth = .9;
    arc(99,67);
    ctx.stroke();
    for(const [y,r,w,color] of [[99,65,2,metal],[102,67,2.5,metal],[105,68,2,metal],
      [109,66,4,'#070d1a'],[112,67,1.5,metal],[116,68,2,metal]]){
      arc(y,r);
      ctx.strokeStyle = color;
      ctx.lineWidth = w;
      ctx.stroke();
    }
    if(!near){
      ctx.beginPath();
      ctx.ellipse(0,117,67,depth,0,0,2*Math.PI);
      ctx.fillStyle = metal;
      ctx.fill();
      ctx.fillStyle = '#050e20a8';
      ctx.fill();
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = metal;
      ctx.stroke();
      ctx.beginPath();
      ctx.ellipse(0,117,62,depth*.89,0,0,2*Math.PI);
      ctx.strokeStyle = '#ffffff32';
      ctx.stroke();
    }
    ctx.restore();
  }

  const reflections = new Path2D(
    'M-51 -85 Q-56 -57 -41 -46 Q-51 -65 -44 -83Z ' +
    'M44 -85 Q51 -67 47 -53 Q56 -67 50 -85Z ' +
    'M-49 68 Q-48 44 -8 12 L-32 49Z M44 64 L14 19 Q49 47 44 64Z'
  );

  return function drawHourglass(ms) {
    const state = levels(ms);
    const {h,base,apex,r,angle,turn} = state;
    const cos = Math.cos(angle);
    ctx.save();
    const lift = Math.sin(angle);
    const hover = 2*Math.sin(ms*Math.PI/2400);
    ctx.save();
    ctx.globalCompositeOperation = 'lighter';
    ctx.translate(479,331);
    ctx.scale(1,.34);
    spark(0,0,222,blue,.92);
    ctx.restore();
    ctx.translate(479,193-12*lift+hover);
    ctx.rotate(angle);
    ctx.scale(.94,.94);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    cap(-1,cos,true);
    cap(1,cos,true);
    ctx.save();
    ctx.clip(chamber);
    const glass = ctx.createLinearGradient(-58,0,58,0);
    for(const [pos,color] of [[0,'#baddff'],[.05,'#0552a3'],[.12,'#000d26'],
      [.31,'#020818'],[.48,'#00134c'],[.5,'#044398'],[.52,'#001754'],
      [.76,'#02091b'],[.93,'#0d3578'],[1,'#efb577']]){
      glass.addColorStop(pos,color);
    }
    ctx.fillStyle = glass;
    ctx.fillRect(-60,-104,120,208);
    ctx.fillStyle = '#78d8ff';
    for(let i=0;i<70;i++){
      const p = flecks[i];
      ctx.globalAlpha = p.alpha*.65;
      ctx.fillRect(p.x,p.y*1.73-80,p.size,p.size);
    }
    ctx.globalAlpha = 1;
    if(turn>0){
      tipSand(state);
    } else {
      if(h>0){
        const sand = new Path2D();
        sand.rect(-55,-h,110,h);
        sandBody(sand,-h,0,true);
        surface(-h,radius(h),radius(h)*.21);
      }
      if(r>0){
        const sand = new Path2D();
        sand.moveTo(-r,base);
        sand.lineTo(0,apex);
        sand.lineTo(r,base);
        sand.lineTo(r,91);
        sand.ellipse(0,91,r,r*.18,0,0,Math.PI);
        sand.closePath();
        sandBody(sand,apex,100,false);
        surface(base,r,r*.18,apex);
      }
    }
    ctx.globalCompositeOperation = 'lighter';
    stream(state);
    spark(0,0,58,blue,.88);
    spark(0,93*cos,83,blue,.85*Math.abs(cos));
    ctx.globalAlpha = .64*Math.abs(cos);
    ctx.fillStyle = '#c8e6ff';
    ctx.scale(cos<0?-1:1,cos<0?-1:1);
    ctx.fill(reflections);
    ctx.restore();
    ctx.lineWidth = 5;
    ctx.strokeStyle = metalGradient(cos<0?-1:1);
    ctx.stroke(chamber);
    ctx.lineWidth = 1.2;
    ctx.strokeStyle = '#c3edff';
    ctx.stroke(chamber);
    ctx.save();
    ctx.scale(.94,1);
    ctx.lineWidth = 1.4;
    ctx.strokeStyle = '#007fff';
    ctx.stroke(chamber);
    ctx.scale(.94,1);
    ctx.lineWidth = .8;
    ctx.strokeStyle = '#5aeaff';
    ctx.stroke(chamber);
    ctx.restore();
    cap(-1,cos,false);
    cap(1,cos,false);
    ctx.restore();
  };
})();
