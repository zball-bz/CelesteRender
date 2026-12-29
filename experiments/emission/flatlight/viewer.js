(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const all = sel => [...document.querySelectorAll(sel)];
  const db = JSON.parse($('catalog').textContent);
  const {W,H,display,countDark} = flatLight;
  let frame, info, reference, serial = 0, pending = 0, active = false, holding = false;
  const controls = ['power','bounce','ev','bloom'];
  const available = new Map();
  let currentChapter;
  const player = $('player');
  function playback(on) {
    $('lab').hidden = on;
    $('reel').hidden = !on;
    $('film').textContent = on ? '返回调光' : currentChapter==='1A' ? '▶ 6 秒' : '▶ 7.3 秒';
    $('film').setAttribute('aria-pressed',String(on));
    if (!on) {
      player.pause();
      return;
    }
    if (player.dataset.chapter !== currentChapter) {
      player.dataset.chapter = currentChapter;
      player.src = 'data:video/webm;base64,'+$('clip-'+currentChapter).textContent.trim();
    }
    $('take').textContent = currentChapter==='1A'
      ? '1A 前三房间 · 360 帧连续 TAS。镜头滚动时，屏外的瓦片与草莓仍参与光照。'
      : '8A 两段实录 · 先看冷热切换，3 秒后看弹块与火球。';
    $('take').textContent += ' 固定曝光，60 fps，Bloom 关闭。';
    player.play().catch(() => {
      if (player.error) $('take').textContent = '此浏览器不支持内嵌预览，请打开单独的 MP4 文件。';
    });
  }

  function paint(canvas, rgb) {
    const ctx = canvas.getContext('2d');
    const im = ctx.createImageData(W,H);
    for (let i=0, j=0; i<rgb.length; i+=3,j+=4) {
      im.data[j] = rgb[i]; im.data[j+1] = rgb[i+1]; im.data[j+2] = rgb[i+2]; im.data[j+3] = 255;
    }
    ctx.putImageData(im,0,0);
  }
  function rate(value, total) {
    const p = 100 * value / total;
    return (p ? p.toFixed(p < 1 ? 2 : 1) : 0) + '%';
  }
  function bar(key, value) {
    $(key+'bar').style.width = (100*value/info.edges)+'%';
    $(key+'n').textContent = value+' / '+info.edges+' · '+rate(value,info.edges);
  }
  function update() {
    pending = 0;
    if (!frame) return;
    const power = $('power').value/100, bounce = $('bounce').value/100, ev = Number($('ev').value);
    $('pv').textContent = power.toFixed(2)+'×';
    $('bv').textContent = bounce.toFixed(2)+'×';
    $('evv').textContent = (ev>0 ? '+' : '')+ev.toFixed(1)+' EV';
    const pixels = display(frame,{power,bounce,ev,bloom:$('bloom').checked ? db.bloom : 0});
    paint($('view'),pixels);
    bar('new', countDark(frame,pixels));
  }
  function schedule() {
    if (!pending) pending = requestAnimationFrame(update);
  }
  function wipe() {
    const x = holding ? 100 : active ? $('wipe').value/10 : 0;
    $('left').style.clipPath = 'inset(0 '+(100-x)+'% 0 0)';
    $('line').style.left = x+'%';
    $('line').hidden = x === 0 || x === 100;
    $('split').textContent = active ? '单图' : '分屏';
    $('split').setAttribute('aria-pressed',String(active));
    $('hint').textContent = active ? '左：对照  /  右：当前' : '拖动画面比较';
    $('referenceText').hidden = !active && !holding;
    all('[data-ref]').forEach(b => b.setAttribute('aria-pressed',String((active || holding) && b.dataset.ref===$('ref').value)));
  }
  function setReference(value, show) {
    if (!reference) return;
    $('ref').value = value;
    paint($('left'),reference[value]);
    $('referenceText').textContent = db.captions[value];
    active = show;
    if (active && (!$('wipe').valueAsNumber || $('wipe').valueAsNumber === 1000)) $('wipe').value = 500;
    if (!active) $('wipe').value = 0;
    wipe();
  }
  function changeSplit() {
    if (!reference) return;
    active = $('wipe').valueAsNumber > 0;
    wipe();
  }
  function reset() {
    $('power').value = $('bounce').value = 100;
    $('ev').value = 0;
    $('bloom').checked = false;
    holding = false;
    setReference('off',false);
    update();
  }
  async function decode(tag) {
    if (available.has(tag)) return available.get(tag);
    const packed = atob($('data-'+tag).textContent.trim());
    const buf = new Uint8Array(packed.length);
    for (let i=0;i<buf.length;i++) buf[i] = packed.charCodeAt(i);
    const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream('deflate'));
    const data = flatLight.unpack(new Uint8Array(await new Response(stream).arrayBuffer()));
    if (available.size >= 3) available.delete(available.keys().next().value);
    available.set(tag,data);
    return data;
  }
  async function select(tag) {
    const version = ++serial;
    $('error').hidden = true;
    try {
      const d = await decode(tag);
      if (version !== serial) return;
      frame = d;
      info = db.scenes.find(k=>k.tag===tag);
      $('description').textContent = info.note;
      $('powerLabel').textContent = info.control;
      const plain = display(d);
      const delta = Uint8ClampedArray.from(plain,(x,i) => Math.abs(x-d.unblocked[i])*3);
      reference = {
        art:d.art, off:d.off, uniform:d.uniform, unblocked:d.unblocked, sources:d.sources,
        local:display(d,{power:0}), direct:display(d,{bounce:0}),
        reflection:display(d,{layer:'reflection'}), delta
      };
      all('[data-ref]').forEach(b=>paint(b.querySelector('canvas'),reference[b.dataset.ref]));
      bar('old',info.previous);
      setReference($('ref').value, active);
      update();
      $('start').hidden = true;
    } catch (e) {
      $('error').hidden = false;
      $('error').textContent = '此浏览器无法解压光场，请用新版 Firefox、Chrome 或 Edge 打开。'+e.message;
      console.error(e);
    }
  }
  function chapter(ch) {
    currentChapter = ch;
    playback(false);
    $('film').hidden = !$('clip-'+ch);
    all('[data-ch]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.ch===ch)));
    const group = db.scenes.filter(s=>s.chapter===ch);
    $('shot').replaceChildren(...group.map(s => new Option(s.name+' · '+s.room,s.tag)));
    $('shot').disabled = group.length===1;
    select(group[0].tag);
  }
  controls.forEach(id => $(id).addEventListener('input',schedule));
  all('[data-ch]').forEach(b=>b.onclick = () => chapter(b.dataset.ch));
  all('[data-ref]').forEach(b=>b.onclick = () => setReference(b.dataset.ref,!active || b.dataset.ref!==$('ref').value));
  $('wipe').oninput = changeSplit;
  $('shot').onchange = () => { playback(false); select($('shot').value); };
  $('film').onclick = () => playback($('reel').hidden);
  $('ref').onchange = () => setReference($('ref').value,true);
  $('split').onclick = () => setReference($('ref').value,!active);
  $('reset').onclick = reset;
  window.addEventListener('keydown', e => {
    if (e.code !== 'Space' || !frame || $('lab').hidden ||
        /BUTTON|SELECT/.test(e.target.tagName) || e.target.type === 'checkbox') return;
    e.preventDefault();
    holding = true;
    wipe();
  });
  function release() {
    if (holding) { holding = false; wipe(); }
  }
  window.addEventListener('keyup',e => { if (e.code==='Space') release(); });
  window.addEventListener('blur',release);

  for (const s of db.scenes) {
    const row = document.createElement('div');
    row.className = 'list';
    const label = document.createElement('span'), tracks = document.createElement('div');
    label.textContent = s.chapter+' · '+s.name;
    for (const n of [s.oldTotal,s.newTotal]) {
      const b = document.createElement('i');
      b.style.width = (100*n/s.total)+'%';
      tracks.append(b);
    }
    const value = document.createElement('output');
    value.textContent = rate(s.oldTotal,s.total)+' → '+rate(s.newTotal,s.total);
    row.append(label,tracks,value);
    $('table').append(row);
  }
  chapter('1A');
})();
