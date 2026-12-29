(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const db = JSON.parse($('db').textContent);
  const canvas = $('canvas'),
    stage = $('stage'),
    context = canvas.getContext('2d', { alpha: false });
  const title = {
    Waiting: '待机',
    WindingUp: '接触',
    Loaded: '蓄力',
    Bouncing: '弹射',
    BounceEnd: '弹射末端',
    Broken: '碎裂',
    Debris: '碎片',
    Reassembling: '重组',
    Flash: '闪光',
    Recovered: '复原',
  };
  const pairs = { furnace: 'frozen', 'cycle-hot': 'cycle-cold', east: 'eastice' };
  const parent = (key) => Object.keys(pairs).find((k) => pairs[k] === key) || key;
  const locations = db.scenes.filter((s) => parent(s.key) === s.key);
  const all = new Map(db.scenes.flatMap((s) => s.frames.map((f, i) => [f.tag, { scene: s, index: i }])));
  const descriptions = {
    lit: ['成片', '直接照明与一次漫反射分开计算，最后才叠加镜头泛光。'],
    original: ['原画', '原始 Gameplay 与同帧视差背景合成，未加本次光照。'],
    previous: ['旧 GI', '同机位原有游戏内 GI 的读回结果，不是本次渲染的底色。'],
    surface: ['自亮', '只看可见自发光 E。热裂隙、弹块核心与外壳、碎片和原有灯光均从各自的独立层识别。'],
    aperture: ['背景注光', '远景到游戏平面的入射能量，显示增益 24×。实体或封闭背景墙处没有开口。'],
    direct: ['直射', '直接照明贡献，显示增益 2×。背景和弹块都可作为光源。'],
    bounce: ['反弹', '表面反射与跨层返光之和，按当前反射率显示，增益 80×。'],
    return: ['跨层返光', '受光的视差岩壁通过开口返回前景的漫反射分量。独立材质参考，显示增益 80×。'],
    glow: ['泛光', '只从自亮提取的光学扩散，显示增益 3×。不反馈到照明。'],
    rho: ['反射率', '独立的线性 RGB 传输反射率，不改变原画颜色。'],
    far: ['远层', '最远层 · bg0 · 虚拟深度 ' + db.materials.planes[0].height + ' px。'],
    mid: ['中层', '中层 · bg1 · 虚拟深度 ' + db.materials.planes[1].height + ' px。'],
    near: ['近层', '近层 · bg2 · 虚拟深度 ' + db.materials.planes[2].height + ' px。'],
  };
  const controls = [
    ['environment', '背景投光', 4, 0.05],
    ['block', '弹块与碎片投光', 4, 0.05],
    ['local', '火墙、火球及道具', 4, 0.05],
    ['visible', '表面自亮', 3, 0.05],
    ['bloom', '镜头泛光', 1.5, 0.01],
    ['ambient', '环境填充', 1, 0.01],
    ['bounce', '反弹强度', 4, 0.05],
  ];
  const presets = [
    ['仅自亮', 'self'],
    ['加背景', 'background'],
    ['加弹块', 'coupled'],
    ['完整', 'final'],
  ];
  let opt = { ...db.defaults },
    current = db.scenes[0],
    index = 0,
    mode = 'lit';
  let frame = null,
    lighting = null,
    loading = false,
    request = 0,
    scheduled = false,
    split = false,
    cut = 0.48;
  let drag = false,
    hold = false,
    timer;
  const meta = () => current.frames[index];
  function pressed(b, active) {
    b.setAttribute('aria-pressed', String(active));
  }
  function button(text, click) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = text;
    b.onclick = click;
    return b;
  }
  function toast(text) {
    clearTimeout(timer);
    $('notice').textContent = text;
    $('notice').hidden = false;
    timer = setTimeout(() => ($('notice').hidden = true), 2800);
  }
  function reference() {
    const base = $('baseline').value;
    if (['original', 'previous'].includes(base)) return lightbox8.display(frame, opt, base);
    const args = { ...opt };
    if (base === 'selfglow') {
      args.environment = 0;
      args.block = 0;
    }
    if (base === 'background') args.block = 0;
    if (base === 'primary') args.bounce = 0;
    if (base === 'legacy') args.rho = 0;
    return lightbox8.display(frame, args, 'lit');
  }
  function paint() {
    if (!frame || loading) return;
    if (!lighting) lighting = lightbox8.evaluate(frame, opt);
    const ab = split && !hold;
    const bytes = hold ? reference() : lightbox8.display(frame, opt, mode, lighting);
    context.putImageData(new ImageData(bytes, 320, 180), 0, 0);
    if (ab) {
      const width = Math.round(320 * cut);
      context.putImageData(new ImageData(reference(), 320, 180), 0, 0, 0, 0, width, 180);
      $('divider').style.left = width / 3.2 + '%';
      $('leftLabel').textContent = $('baseline').selectedOptions[0].textContent.split('· ')[1];
      $('rightLabel').textContent = descriptions[mode][0];
    }
    $('labels').hidden = $('divider').hidden = !ab;
    $('baseline').hidden = !split;
    pressed($('split'), split);
    canvas.dataset.drawn = meta().tag + ':' + mode;
  }
  function schedule(change = false) {
    if (change) lighting = null;
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      paint();
    });
  }
  function show(modeKey) {
    mode = modeKey;
    for (const b of document.querySelectorAll('#views button,#planes button'))
      pressed(b, b.dataset.mode === mode);
    $('caption').textContent = descriptions[mode][1];
    schedule();
  }
  function adjust(k) {
    const keep = {
      surface: ['visible'],
      aperture: ['environment'],
      direct: ['environment', 'block', 'local'],
      bounce: ['environment', 'block', 'local', 'rho', 'bounce'],
      return: ['environment', 'block', 'local', 'bounce'],
      glow: ['visible', 'bloom'],
    };
    if (mode !== 'lit' && !keep[mode]?.includes(k)) show('lit');
    schedule(true);
  }
  const updates = [];
  for (const [k, label, max, step] of controls) {
    const box = document.createElement('div');
    box.className = 'slide';
    const header = document.createElement('label');
    header.htmlFor = 'mix-' + k;
    header.textContent = label;
    const value = document.createElement('output');
    header.append(value);
    const slider = document.createElement('input');
    slider.type = 'range';
    slider.id = 'mix-' + k;
    slider.min = 0;
    slider.max = max;
    slider.step = step;
    slider.title = '双击还原';
    function sync() {
      const noSource = (k === 'block' || k === 'local') && meta().counts[k] === 0;
      slider.disabled = noSource;
      slider.style.setProperty('--pos', (100 * opt[k]) / max + '%');
      slider.value = opt[k];
      value.textContent = noSource ? '无投光' : opt[k].toFixed(2) + '×';
    }
    slider.oninput = () => {
      opt[k] = +slider.value;
      sync();
      adjust(k);
      syncPresets();
    };
    slider.ondblclick = () => {
      opt[k] = db.defaults[k];
      sync();
      adjust(k);
      syncPresets();
    };
    box.append(header, slider);
    $(k === 'bounce' ? 'reflect' : 'energy').append(box);
    updates.push(sync);
  }
  function syncPresets() {
    for (const b of $('recipes').children) {
      const defaults = { ...db.defaults, ...db.presets[b.dataset.id] };
      pressed(
        b,
        Object.keys(defaults).every((k) => defaults[k] === opt[k])
      );
    }
    pressed($('ownRho'), !!opt.rho);
    pressed($('artRho'), !opt.rho);
    $('rhoHelp').textContent = opt.rho
      ? '按材质反射，保留原画明暗。点击「反弹」可单独检查一次反射。'
      : '改用原画线性颜色反射，暗部会额外损失能量。贴图与直射保持不变。';
  }
  function apply(id) {
    opt = { ...db.defaults, ...db.presets[id] };
    syncPresets();
    updates.forEach((f) => f());
    show('lit');
    schedule(true);
  }
  for (const [label, id] of presets) {
    const b = button(label, () => apply(id));
    b.dataset.id = id;
    $('recipes').append(b);
  }
  $('reset').onclick = () => apply('final');
  $('ownRho').onclick = () => {
    opt.rho = 1;
    syncPresets();
    adjust('rho');
  };
  $('artRho').onclick = () => {
    opt.rho = 0;
    syncPresets();
    adjust('rho');
  };
  for (const key of [
    'lit',
    'original',
    'previous',
    'surface',
    'aperture',
    'direct',
    'bounce',
    'return',
    'glow',
    'rho',
  ]) {
    if (key === 'surface' || key === 'rho') $('views').append(document.createElement('i'));
    const b = button(descriptions[key][0], () => show(key));
    b.dataset.mode = key;
    b.title = descriptions[key][1];
    $('views').append(b);
  }
  for (const [i, key] of ['far', 'mid', 'near'].entries()) {
    const b = button('', () => show(key));
    b.dataset.mode = key;
    const c = document.createElement('canvas');
    c.width = 320;
    c.height = 180;
    c.id = 'plane' + i;
    const caption = document.createElement('span');
    caption.textContent = descriptions[key][0] + ' · ' + db.materials.planes[i].height;
    b.append(c, caption);
    $('planes').append(b);
  }
  $('exitLayer').onclick = () => show('lit');
  function readout() {
    if (!frame) return;
    const f = meta();
    $('position').textContent = '320 × 180   /   ' + f.origin.join(', ');
    const n = f.blocks.filter((b) => b.pixels > 0).length;
    $('role').textContent = n ? n + ' 个可见弹块' : '无可见弹块';
  }
  function pick(e) {
    if (!frame || loading) return;
    const b = stage.getBoundingClientRect(),
      ratio = (e.clientX - b.left) / b.width;
    if (drag) {
      cut = Math.min(0.97, Math.max(0.03, ratio));
      schedule();
      return;
    }
    const x = Math.max(0, Math.min(319, Math.floor(ratio * 320)));
    const y = Math.max(0, Math.min(179, Math.floor(((e.clientY - b.top) * 180) / b.height)));
    const p = (y * 320 + x) * 4,
      t = frame.tags,
      flag = frame.material[p + 1];
    $('position').textContent =
      x + ', ' + y + '   /   ' + (meta().origin[0] + x) + ', ' + (meta().origin[1] + y);
    const obj = meta().blocks.find((s) => s.owner === t[p + 2]);
    let type =
      flag & 2
        ? '角色'
        : obj
          ? (obj.ice ? '冰块' : '岩浆弹块') + ' · ' + (title[obj.pose] || obj.pose)
          : t[p + 1]
            ? ['', '远层', '中层', '近层'][t[p + 1]] + ' bg' + (t[p + 1] - 1)
            : flag & 16
              ? '前景岩石'
              : flag & 32
                ? '背景瓦片'
                : '其他图层';
    $('role').textContent = type + (t[p] ? ' · 自亮' : '');
  }
  function setScene() {
    const f = meta(),
      g = parent(current.key);
    document.documentElement.dataset.mode = f.mode;
    $('room').textContent = locations.find((s) => s.key === g).label;
    $('code').textContent = '8A / ' + f.room;
    $('thermal').hidden = !pairs[g];
    pressed($('hot'), f.mode === 'Hot');
    pressed($('cold'), f.mode === 'Cold');
    $('timeline').hidden = current.frames.length === 1;
    $('frame').textContent = index + 1 + ' / ' + current.frames.length;
    const block = f.blocks[0];
    const desc = f.pose
      ? (title[f.pose] || f.pose) +
        ' · ' +
        (block.gain ? '状态倍率 ' + block.gain.toFixed(2) + '×' : '弹块本体无热投光')
      : '镜头 ' + f.origin.join(', ');
    $('pose').textContent = desc;
    $('states').replaceChildren();
    for (const [i, m] of current.frames.entries()) {
      const text = m.pose
        ? title[m.pose]
        : current.key === 'run'
          ? 'x ' + m.origin[0]
          : '采样 ' + (i + 1);
      const b = button(text || m.pose, () => load(current, i));
      pressed(b, i === index);
      $('states').append(b);
    }
    const focus = $('states').children[index],
      list = $('states');
    if (focus && list.scrollWidth > list.clientWidth)
      list.scrollLeft +=
        focus.getBoundingClientRect().left -
        list.getBoundingClientRect().left -
        list.clientWidth / 2 +
        focus.offsetWidth / 2;
    $('ports').textContent = f.ports;
    $('luminous').textContent = f.lampPixels;
    $('samples').textContent = f.counts.block;
    for (const [i, name] of ['far', 'mid', 'near'].entries()) {
      $('plane' + i)
        .getContext('2d')
        .putImageData(new ImageData(lightbox8.display(frame, opt, name), 320, 180), 0, 0);
    }
    for (const b of $('shots').children) pressed(b, b.dataset.scene === g);
    updates.forEach((fn) => fn());
    syncPresets();
    readout();
    show(mode);
  }
  async function load(sc, i = 0, preset = null) {
    const ticket = ++request;
    loading = true;
    hold = drag = false;
    $('wait').hidden = false;
    $('wait').textContent = '读取实录数据…';
    try {
      const f = sc.frames[i];
      const text = $('data-' + f.tag).textContent;
      const bytes = atob(text),
        compressed = new Uint8Array(bytes.length);
      for (let j = 0; j < bytes.length; j++) compressed[j] = bytes.charCodeAt(j);
      const reader = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('deflate'));
      const raw = new Uint8Array(await new Response(reader).arrayBuffer());
      if (ticket !== request) return;
      const s = lightbox8.unpack(raw, f, db);
      current = sc;
      index = i;
      frame = s;
      lighting = null;
      if (preset) {
        opt = { ...preset.controls };
        mode = preset.mode;
        split = false;
        $('baseline').value = 'selfglow';
      }
      loading = false;
      $('wait').hidden = true;
      setScene();
      paint();
    } catch (error) {
      if (ticket !== request) return;
      console.error(error);
      loading = false;
      $('wait').textContent = '无法读取数据，请用新版 Firefox、Chrome 或 Edge 打开完整文件。';
    }
  }
  function changeTemp(ice) {
    if (loading) return;
    const hot = parent(current.key);
    const other = db.scenes.find((s) => s.key === (ice ? pairs[hot] : hot));
    if (!other || other === current) return;
    const i = meta().pose ? other.frames.findIndex((f) => f.pose === meta().pose) : 0;
    return load(other, Math.max(i, 0));
  }
  $('hot').onclick = () => changeTemp(false);
  $('cold').onclick = () => changeTemp(true);
  for (const s of locations) {
    const b = button('', () => load(s));
    b.className = 'shot';
    b.dataset.scene = s.key;
    const img = new Image();
    img.src = s.image;
    img.alt = '';
    const text = document.createElement('span'),
      room = document.createElement('b');
    room.textContent = s.frames[0].room;
    text.append(room, s.label);
    b.append(img, text);
    $('shots').append(b);
  }
  $('shotCount').textContent = locations.length + ' 个机位 · ' + all.size + ' 帧';
  $('split').onclick = () => {
    split = !split;
    hold = false;
    schedule();
  };
  $('baseline').onchange = () => schedule();
  stage.onpointerdown = (e) => {
    if (!frame || loading) return;
    stage.focus({ preventScroll: true });
    if (e.target.closest('#divider')) {
      stage.setPointerCapture(e.pointerId);
      drag = true;
    }
    pick(e);
  };
  stage.onpointermove = pick;
  stage.onpointerup = stage.onpointercancel = stage.onlostpointercapture = () => (drag = false);
  stage.onpointerleave = () => {
    if (!drag) readout();
  };
  function next(step) {
    if (loading || current.frames.length < 2) return;
    const len = current.frames.length;
    return load(current, (index + len + step) % len);
  }
  $('next').onclick = () => next(1);
  $('prev').onclick = () => next(-1);
  window.onkeydown = (e) => {
    if (loading || !frame || ['BUTTON', 'INPUT', 'SELECT'].includes(e.target.tagName)) return;
    if (e.code === 'Space') {
      e.preventDefault();
      hold = true;
      schedule();
    }
    if (e.key === 'ArrowLeft') next(-1);
    if (e.key === 'ArrowRight') next(1);
  };
  function release() {
    hold = drag = false;
    schedule();
  }
  window.onkeyup = (e) => {
    if (e.code === 'Space') release();
  };
  window.onblur = release;
  function download(blob, name) {
    const url = URL.createObjectURL(blob),
      a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
  }
  $('png').onclick = () => {
    if (loading || !frame) return;
    paint();
    const name = meta().tag + '-' + mode + '.png';
    canvas.toBlob((blob) => blob && download(blob, name));
  };
  function presetData() {
    const supported = ['lit', 'surface', 'direct', 'bounce', 'glow', 'aperture', 'return'];
    return {
      version: db.format,
      tag: meta().tag,
      mode: supported.includes(mode) ? mode : 'lit',
      controls: opt,
    };
  }
  $('save').onclick = () => {
    if (loading || !frame) return;
    const p = presetData();
    download(
      new Blob([JSON.stringify(p, null, 2)], { type: 'application/json' }),
      p.tag + '-core8a.json'
    );
  };
  function validate(p) {
    if (
      !p ||
      p.version !== db.format ||
      !all.has(p.tag) ||
      !['lit', 'surface', 'direct', 'bounce', 'glow', 'aperture', 'return'].includes(p.mode)
    )
      throw Error('frame');
    const v = p.controls;
    if (
      !v ||
      Object.keys(v).length !== Object.keys(db.defaults).length ||
      ![0, 1].includes(v.rho) ||
      !controls.every(([k, l, max]) => Number.isFinite(v[k]) && v[k] >= 0 && v[k] <= max)
    )
      throw Error('controls');
    return all.get(p.tag);
  }
  $('open').onclick = () => $('preset').click();
  $('preset').onchange = async (e) => {
    try {
      const file = e.target.files[0];
      if (!file) return;
      if (file.size > 8192) throw Error('preset length');
      const p = JSON.parse(await file.text()),
        target = validate(p);
      await load(target.scene, target.index, p);
      if ($('wait').hidden) toast('已载入预设');
    } catch (error) {
      toast('预设格式不匹配，未改变参数。');
    } finally {
      e.target.value = '';
    }
  };
  load(current);
})();
