const $ = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];

const nav = $('nav');
const menu = $('#menu');
function showMenu(open) {
  menu.setAttribute('aria-expanded', open);
  nav.classList.toggle('open', open);
}
menu.onclick = () => showMenu(!nav.classList.contains('open'));
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) showMenu(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && nav.classList.contains('open')) {
    showMenu(false);
    menu.focus();
  }
});
const links = all('nav a');
// 到达页面底部时选中最后一节，避免短章节始终无法成为当前导航项。
function highlightSection() {
  const last = window.scrollY + innerHeight >= document.documentElement.scrollHeight - 2;
  const active = last ? links.at(-1) : links.filter(link => $(link.hash).getBoundingClientRect().top < innerHeight * .35).at(-1) || links[0];
  if (!active || active.hasAttribute('aria-current')) return;
  links.forEach(link => link.removeAttribute('aria-current'));
  active.setAttribute('aria-current','location');
}
window.addEventListener('scroll', highlightSection, {passive:true});
window.addEventListener('resize',highlightSection);
highlightSection();

// Reveal content once. Keep section boxes stationary for anchor navigation.
if ('IntersectionObserver' in window && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const reveal = new IntersectionObserver((entries, observer) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.remove('awaiting-entry');
      observer.unobserve(entry.target);
    }
  }, {rootMargin:'0px 0px -7% 0px', threshold:.08});
  for (const part of all('main > .block > *')) {
    part.classList.add('awaiting-entry');
    reveal.observe(part);
  }
}

// A common single-choice control for the four interactive sections.
function choices(selector, render) {
  const buttons = all(selector + ' button');
  function select(index) {
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', index === i));
    render(index, buttons[index]);
  }
  buttons.forEach((button,i) => button.onclick = () => select(i));
  select(0);
  return select;
}
choices('.steps', index => {
  $('.diagram').dataset.step = index;
});
// Redis调度实验.md — 第二阶段配对性能与消融 / 固定策略对照
const trials = [
  {before:'2.385',after:'0.102',throughput:'+0.63%',description:'每 25 ms 唤醒一次。识别到低频唤醒后，自适应调度将 P99 迟发降低了 94.58%。'},
  {before:'3.019',after:'0.218',throughput:'−0.44%',description:'每秒 2,000 次 GET。固定 1 ms 抢占将请求 P99 降低了 92.78%，后台吞吐从每秒 16,023 块变为 15,953 块。',redis:true},
  {before:'0.729',after:'0.082',throughput:'−1.66%',description:'每 5 ms 唤醒一次。自适应调度将 P99 迟发降低了 88.77%，后台计算进度略有下降。'}
];
const selectTrial = choices('.workloads', index => {
  const trial = trials[index];
  $('.chart h3').textContent = trial.redis ? 'Redis 请求延迟 · P99' : '定时器唤醒迟发 · P99';
  $('.chart .row span').textContent = trial.redis ? '固定 1 ms 抢占' : '自适应调度';
  // Keep all three workloads on the same 0–4 ms scale.
  const labels = all('.chart strong');
  const bars = all('.chart .track div');
  [trial.before, trial.after].forEach((value,i) => {
    labels[i].textContent = value + ' ms';
    bars[i].style.width = (Number(value)/4*100) + '%';
  });
  $('.trade strong').textContent = trial.throughput;
  $('.trade p').textContent = trial.description;
});
all('[data-result]').forEach(link => link.onclick = () => selectTrial(Number(link.dataset.result)));

const modal = $('dialog');
const screenImage = $('.screen img');
choices('.views', (index, button) => {
  screenImage.src = 'assets/' + button.dataset.file + '.png';
  screenImage.alt = button.textContent + ' · 历史回放';
});
$('.screen').onclick = () => {
  $('dialog img').src = screenImage.src;
  $('dialog img').alt = screenImage.alt;
  modal.showModal();
};
modal.onclick = event => {
  if (event.target !== $('dialog img')) modal.close();
};

const demos = [
  ['Windows / Linux · Python 3.9+', 'python -X utf8 -B web/serve.py',
    '服务启动后，在浏览器中输入终端显示的地址，选择「历史回放」。按 Ctrl+C 停止服务。'],
  ['Linux · Python 3', 'python3 -m oeagent doctor\npython3 -m oeagent run --offline --interval 0.25 --samples 8',
    '先检查内核能力，再以 250 ms 为间隔采样 8 次，查看当前负载与策略建议。'],
  ['Linux · Python 3', 'python3 -m oeagent chat --offline',
    '进入离线交互终端，输入 <code>/status</code> 查看当前系统状态。']
];
const copy = $('#copy-code');
const command = $('pre code');
let resetCopy;
const selectDemo = choices('.demos', index => {
  const [os, code, hint] = demos[index];
  $('#os').textContent = os;
  command.textContent = code;
  $('.hint').innerHTML = hint;
  $('#copy-code span').textContent = '复制命令';
});
$('.preview .link').onclick = () => selectDemo(0);
copy.onclick = async () => {
  let done = false;
  try {
    await navigator.clipboard.writeText(command.textContent);
    done = true;
  } catch {
    const range = document.createRange();
    range.selectNodeContents(command);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    done = document.execCommand('copy');
    if (done) selection.removeAllRanges();
  }
  $('#copy-code span').textContent = done ? '已复制' : '请手动复制';
  clearTimeout(resetCopy);
  resetCopy = setTimeout(() => $('#copy-code span').textContent = '复制命令',2000);
};
