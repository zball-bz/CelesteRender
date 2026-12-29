const $ = (id) => document.getElementById(id);
const study = JSON.parse($('index').textContent);
const views = [
  ['off', '原画', '同帧原始像素。'],
  ['self', '仅自亮', '保留火墙、火球和道具的光，关闭新增投光和泛光。'],
  ['background', '加背景', '加入三层视差背景的辐射与反射，不开泛光。'],
  ['coupled', '加弹块', '再打开热态弹块和碎片的投光，仍不加泛光。'],
  ['final', '完整', '跨层照明与一次漫反射，最后叠加镜头泛光。'],
  ['aperture', '注光', '开口处注入前景的背景能量，显示增益 24×。'],
  ['return', '返光', '视差岩壁受光后反射到前景的部分，显示增益 80×。'],
];
let split = false,
  playing = false,
  cut = 0.46,
  view = 'final';
const clip = $('clip'),
  handle = $('handle');
function show() {
  const scene = study.shots[+$('scene').value];
  $('still').hidden = playing;
  $('reel').hidden = !playing;
  $('play').textContent = playing ? '返回静帧' : '实录 7.3 s';
  $('play').setAttribute('aria-pressed', String(playing));
  $('split').hidden = playing;
  $('measure').hidden = !study.metrics || playing || +$('scene').value !== 0;
  $('render').src = scene.outputs[view];
  $('base').src = scene.outputs.self;
  $('split').setAttribute('aria-pressed', String(split));
  $('base').hidden = $('labels').hidden = handle.hidden = !split;
  $('base').style.clipPath = 'inset(0 ' + (100 - 100 * cut) + '% 0 0)';
  handle.style.left = cut * 100 + '%';
  for (const [k, label, hint] of views) {
    $('v' + k).setAttribute('aria-pressed', String(view === k));
    if (k === view) {
      $('current').textContent = label;
      $('info').textContent = k === 'coupled' && !scene.block ? '当前帧没有热态弹块投光。' : hint;
    }
  }
  $('state').textContent = scene.ports + ' 个注光区域';
}
study.shots.forEach((s, i) => $('scene').add(new Option(s.title, i)));
for (const [key, label] of views) {
  const b = document.createElement('button');
  b.id = 'v' + key;
  b.textContent = label;
  b.onclick = () => {
    view = key;
    show();
  };
  $('modes').append(b);
}
if (study.metrics) {
  const m = study.metrics,
    amount = [m.top_red, m.left_red, m.block_near_red];
  document.querySelectorAll('.bar').forEach((node, i) => {
    node.querySelector('b').style.width = (amount[i] * 100) / 15 + '%';
    node.querySelector('output').textContent = '+' + amount[i].toFixed(2);
  });
}
$('scene').onchange = () => {
  clip.pause();
  playing = false;
  show();
};
$('play').hidden = !study.clip;
$('play').onclick = () => {
  playing = !playing;
  show();
  if (playing) {
    if (!clip.hasAttribute('src')) clip.src = study.clip;
    clip.play().catch(() => {
      $('reel').querySelector('.readout span').textContent = '请点击播放器，或打开下方对照视频文件。';
    });
  } else clip.pause();
};
$('split').onclick = () => {
  split = !split;
  show();
};
handle.onpointerdown = (e) => handle.setPointerCapture(e.pointerId);
handle.onpointermove = (e) => {
  if (!handle.hasPointerCapture(e.pointerId)) return;
  const rect = $('stage').getBoundingClientRect();
  cut = Math.min(0.98, Math.max(0.02, (e.clientX - rect.left) / rect.width));
  handle.style.left = cut * 100 + '%';
  $('base').style.clipPath = 'inset(0 ' + (100 - cut * 100) + '% 0 0)';
};
show();
