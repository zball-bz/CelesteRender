const $ = (id) => document.getElementById(id);
const db = JSON.parse($('index').textContent);
const ctx = $('screen').getContext('2d', { alpha: false });
let model,
  seq = 0,
  mix,
  key = 'lit',
  split = false,
  pos = 0.5,
  pending = false;
const options = [
  ['self', '表面自亮', 3, 0.05],
  ['power', '向外投光', 4, 0.05],
  ['bounce', '一次反弹', 5, 0.1],
  ['bloom', '镜头泛光', 1.5, 0.01],
];
const modes = [
  ['lit', '合成'],
  ['surface', '自发光'],
  ['direct', '直射'],
  ['bounce', '反弹'],
  ['glow', '泛光'],
  ['original', '原画'],
];
const scene = () => db.scenes[+$('scene').value];
function pressed(node, on) {
  node.setAttribute('aria-pressed', String(on));
}
function update() {
  if (pending) return;
  pending = true;
  requestAnimationFrame(() => {
    pending = false;
    draw();
  });
}
function draw() {
  if (!model) return;
  const fields = emission.evaluate(model, mix);
  const output = (v) => new ImageData(emission.resolve(model, mix, v, fields), 320, 180);
  ctx.putImageData(output(key), 0, 0);
  if (split) {
    ctx.putImageData(output('ambient'), 0, 0, 0, 0, Math.round(pos * 320), 180);
    $('bar').style.left = pos * 100 + '%';
    $('after').textContent = modes.find((t) => t[0] === key)[1];
  }
  $('bar').hidden = $('compare').hidden = !split;
  pressed($('split'), split);
  for (const [k] of modes) pressed($(k + 'Mode'), k === key);
  for (const [k] of options) {
    $(k).value = mix[k];
    $(k + 'Out').textContent = mix[k].toFixed(2) + '×';
  }
  for (const field of model.fields) pressed($('l' + field.id), mix.lights[field.key].on);
  const help = {
    lit: '点光源名称可开关这一类光。分屏时可拖动分界线。',
    original: '同帧原始像素，无重新打光。',
    surface: '可见发光像素；远景只自亮，随身灯只投光。',
    direct: '遮挡后的直接贡献，显示增益 2×。',
    bounce: '第一跳漫反射，显示增益 80×。',
    glow: '自亮层产生的屏幕光晕，显示增益 3×；不参与投光。',
  };
  $('message').textContent = model.fields.length ? help[key] : '负例：白雪很亮，但没有任何局部发光源。';
}
function reset() {
  if (!model) return;
  mix = emission.defaults(scene());
  key = 'lit';
  pos = 0.5;
  split = false;
  $('groups').replaceChildren();
  $('groups').hidden = !model.fields.length;
  for (const f of model.fields) {
    const light = { gain: 1, on: true, filter: '#ffffff' };
    mix.lights[f.key] = light;
    const b = document.createElement('button');
    b.id = 'l' + f.id;
    const dot = document.createElement('i');
    dot.style.backgroundColor = f.color;
    b.append(dot, f.name);
    b.onclick = () => {
      light.on = !light.on;
      if (key === 'original') key = 'lit';
      update();
    };
    $('groups').append(b);
  }
  draw();
}
async function load() {
  const ticket = ++seq,
    fr = scene().frames[0];
  const bytes = Uint8Array.from(atob($('blob-' + fr.tag).textContent), (c) => c.charCodeAt(0));
  const raw = await new Response(
    new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'))
  ).arrayBuffer();
  if (ticket !== seq) return;
  model = emission.unpack(new Uint8Array(raw), fr, db.groups, db.masks);
  reset();
}
db.scenes.forEach((s, i) => $('scene').add(new Option(s.chapter + ' · ' + s.label, i)));
$('scene').onchange = load;
for (const [k, label] of modes) {
  const b = document.createElement('button');
  b.id = k + 'Mode';
  b.textContent = label;
  b.onclick = () => {
    key = k;
    update();
  };
  $('views').append(b);
}
for (const [k, name, max, step] of options) {
  const wrap = document.createElement('div');
  wrap.innerHTML =
    '<label for="' +
    k +
    '">' +
    name +
    '<output id="' +
    k +
    'Out"></output></label><input type="range" min="0" max="' +
    max +
    '" step="' +
    step +
    '" id="' +
    k +
    '">';
  $('knobs').append(wrap);
  $(k).oninput = () => {
    if (!model) return;
    mix[k] = +$(k).value;
    if (
      !{ self: ['surface', 'glow'], power: ['direct', 'bounce'], bounce: ['bounce'], bloom: ['glow'] }[
        k
      ].includes(key)
    )
      key = 'lit';
    update();
  };
}
$('reset').onclick = reset;
$('split').onclick = () => {
  split = !split;
  update();
};
$('bar').onpointerdown = (e) => $('bar').setPointerCapture(e.pointerId);
$('bar').onpointermove = (e) => {
  if (!$('bar').hasPointerCapture(e.pointerId)) return;
  const r = $('stage').getBoundingClientRect();
  pos = Math.min(0.97, Math.max(0.03, (e.clientX - r.left) / r.width));
  update();
};
load();
