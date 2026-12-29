(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const catalog = JSON.parse($('index').textContent);
  const canvas = $('screen'),
    context = canvas.getContext('2d', { alpha: false });
  const stage = $('stage'),
    scenes = catalog.scenes;
  const views = [
    ['lit', '合成', '原始底色与环境光，加上表面自亮、材质直射、一次漫反射和可选的镜头泛光。'],
    ['original', '原画', '原始 Gameplay 叠加同帧背景，不含新光源。'],
    ['previous', '原 GI', '游戏中捕获的 GI 合成，未叠加本次的光。拍摄时还未进行 HUD、扭曲和最终泛光。'],
    ['surface', '自发光', '只看可见发光像素 E，按峰值压缩显示。玩家随身灯只投光，不把人物变成灯泡。'],
    ['taps', '投光位置', '实际送到光照计算的采样点。远景装饰没有采样点；暗灰表示实体遮挡。'],
    ['direct', '直射', '灯光经遮挡后落在材质上的直接贡献，显示增益 2×。不含物体自亮。'],
    ['bounce', '反弹', '从首个其他实体表面采集的单次漫反射。显示增益 80×；不是对画面做模糊。'],
    ['glow', '泛光', '只看自亮层产生的光晕，显示增益 3×。它不参与直射或反弹。'],
    ['height', '高度', '瓦片轮廓与微高度的合成。高度只影响受光，不移动原来的像素。'],
    ['normal', '法线', '由地形和世界坐标的微高度梯度生成；X 向右、Y 向下、Z 朝观察者。'],
    ['rough', '粗糙度', '白色表示粗糙，黑色表示平滑。'],
    ['through', '透光', '前景按连续实体段计算透射率。灰色是背景，无材质表面标为黑色。'],
  ];
  const sliders = [
    ['ambient', '环境光', 0, 1, 0.01],
    ['self', '表面自亮', 0, 3, 0.05],
    ['power', '向外投光', 0, 4, 0.05],
    ['bounce', '一次反弹', 0, 5, 0.1],
    ['bloom', '镜头泛光', 0, 1.5, 0.01],
    ['relief', '凹凸与高光', 0, 1, 0.01],
  ];
  const settings = scenes.map(emission.defaults);
  let active = 0,
    frameIndex = 0,
    mode = 'lit',
    split = false,
    cut = 0.5,
    held = false;
  let selected = '',
    solo = '',
    pending = false,
    sequence = 0,
    busy = false,
    drag = false;
  let state = null,
    fields = null,
    timer = 0;
  let maskEdits = {},
    maskKey = '',
    brush = 0,
    stamping = false;
  const scene = () => scenes[active],
    frame = () => scene().frames[frameIndex],
    options = () => settings[active];
  const pressed = (node, on) => node.setAttribute('aria-pressed', String(!!on));
  function toast(text) {
    clearTimeout(timer);
    $('notice').textContent = text;
    $('notice').hidden = false;
    timer = setTimeout(() => ($('notice').hidden = true), 2600);
  }
  function button(label, action) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = label;
    b.onclick = action;
    return b;
  }
  function number(n) {
    return n.toFixed(2) + '×';
  }
  function currentMix() {
    const opt = { ...options(), masks: maskEdits };
    if (!solo) return opt;
    const lights = {};
    for (const f of state.fields) {
      const obj = emission.setting(opt, f.key);
      lights[f.key] = { ...obj, on: f.key === solo };
    }
    return { ...opt, lights };
  }
  function draw() {
    if (!state || busy) return;
    const opt = currentMix();
    if (!fields) fields = emission.evaluate(state, opt);
    const resolve = (name) => emission.resolve(state, opt, name, fields);
    const before = $('against').value;
    const showSplit = split && !held;
    context.putImageData(new ImageData(resolve(held ? before : mode), 320, 180), 0, 0);
    if (showSplit) {
      const at = Math.round(320 * cut);
      context.putImageData(new ImageData(resolve(before), 320, 180), 0, 0, 0, 0, at, 180);
      $('divider').style.left = at / 3.2 + '%';
      $('leftTag').textContent = $('against').selectedOptions[0].textContent.split('· ')[1];
      $('rightTag').textContent = views.find((v) => v[0] === mode)[1];
    }
    for (const k of ['divider', 'leftTag', 'rightTag']) $(k).hidden = !showSplit;
    $('against').hidden = !split;
    pressed($('compare'), split);
    canvas.dataset.frame = frame().tag + ':' + mode;
  }
  function schedule(invalidate = false) {
    if (invalidate) fields = null;
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      draw();
    });
  }
  function view(next) {
    mode = next;
    for (const b of $('views').querySelectorAll('button')) pressed(b, b.dataset.mode === mode);
    $('hint').textContent = views.find((v) => v[0] === mode)[2];
    schedule();
  }
  function change(key) {
    const related = {
      surface: ['self', 'gain', 'filter'],
      direct: ['power', 'relief', 'gain', 'filter'],
      bounce: ['power', 'bounce', 'gain', 'filter'],
      glow: ['self', 'bloom', 'gain', 'filter'],
    };
    if (mode !== 'lit' && !related[mode]?.includes(key)) view('lit');
    schedule(!['ambient', 'bloom'].includes(key));
  }
  function slider(parent, [key, label, min, max, step], read, write, initial) {
    const block = document.createElement('div');
    block.className = 'slide';
    const title = document.createElement('label');
    title.htmlFor = key;
    title.textContent = label;
    const value = document.createElement('output');
    title.append(value);
    const input = document.createElement('input');
    input.id = key;
    input.type = 'range';
    input.min = min;
    input.max = max;
    input.step = step;
    input.title = '双击还原';
    function sync() {
      const v = read();
      input.value = v;
      value.textContent = number(v);
      input.style.setProperty('--fill', (100 * (v - min)) / (max - min) + '%');
    }
    input.oninput = () => {
      write(+input.value);
      sync();
      change(key);
    };
    input.ondblclick = () => {
      write(initial());
      sync();
      change(key);
    };
    block.append(title, input);
    parent.append(block);
    return sync;
  }
  const sync = sliders.map((def) =>
    slider(
      $('controls'),
      def,
      () => options()[def[0]],
      (v) => {
        options()[def[0]] = v;
      },
      () => emission.defaults(scene())[def[0]]
    )
  );
  function edit() {
    const opt = options();
    if (!opt.lights[selected]) opt.lights[selected] = { ...emission.setting(opt, selected) };
    return opt.lights[selected];
  }
  const syncGain = slider(
    $('gainBox'),
    ['gain', '此类光源强度', 0, 4, 0.05],
    () => emission.setting(options(), selected).gain,
    (v) => {
      edit().gain = v;
    },
    () => 1
  );
  function fillMasks(list, picked) {
    const keys = [...new Set(list.map((r) => r.mask).filter(Boolean))];
    $('maskPanel').hidden = !keys.length;
    if (!keys.length) {
      maskKey = '';
      return;
    }
    maskKey = keys.includes(picked) ? picked : keys.includes(maskKey) ? maskKey : keys[0];
    const select = $('maskSelect');
    select.replaceChildren();
    for (const [i, k] of keys.entries()) {
      const m = catalog.masks[k];
      select.add(new Option(i + 1 + ' · ' + m.kind + '　' + m.width + ' × ' + m.height, k));
    }
    select.value = maskKey;
    select.hidden = keys.length < 2;
    drawMask();
  }
  function drawMask() {
    if (!maskKey) return;
    const m = catalog.masks[maskKey],
      grid = maskEdits[maskKey] || m.pixels;
    const canvas = $('maskGrid'),
      unit = Math.min(26, Math.floor(146 / Math.max(m.width, m.height)));
    canvas.width = m.width * unit;
    canvas.height = m.height * unit;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#343744';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    for (let i = 0; i < grid.length; i++) {
      const x = i % m.width,
        y = Math.floor(i / m.width),
        weight = grid[i] / 255;
      ctx.fillStyle = m.pixels[i]
        ? 'rgb(' +
          [15 + 240 * weight, 17 + 183 * weight, 23 + 96 * weight].map(Math.round).join(',') +
          ')'
        : '#282b34';
      ctx.fillRect(x * unit, y * unit, unit - 1, unit - 1);
    }
    $('maskSize').textContent = m.width + ' × ' + m.height + (maskEdits[maskKey] ? ' · 已修改' : '');
    $('maskInfo').textContent =
      '点击或拖动调整灯芯。灰格受保护，右键复原。共用 ' + m.uses + ' 处，含跨帧实例；不会改变投光。';
    $('resetMask').disabled = !maskEdits[maskKey];
  }
  function setMask(key, grid) {
    const original = catalog.masks[key].pixels;
    if (grid.every((v, i) => v === original[i])) delete maskEdits[key];
    else maskEdits[key] = grid;
    drawMask();
    if (!['lit', 'surface', 'glow'].includes(mode)) view('surface');
    schedule(true);
  }
  function paint(e) {
    if (!maskKey || !stamping) return;
    const m = catalog.masks[maskKey],
      r = $('maskGrid').getBoundingClientRect();
    const x = Math.floor(((e.clientX - r.left) * m.width) / r.width);
    const y = Math.floor(((e.clientY - r.top) * m.height) / r.height);
    if (x < 0 || y < 0 || x >= m.width || y >= m.height) return;
    const i = y * m.width + x;
    if (!m.pixels[i]) return;
    const copy = (maskEdits[maskKey] || m.pixels).slice();
    copy[i] = e.buttons & 2 ? m.pixels[i] : brush;
    setMask(maskKey, copy);
  }
  const grid = $('maskGrid');
  grid.onpointerdown = (e) => {
    e.preventDefault();
    stamping = true;
    grid.setPointerCapture(e.pointerId);
    paint(e);
  };
  grid.onpointermove = paint;
  grid.onlostpointercapture = grid.onpointercancel = grid.onpointerup = () => (stamping = false);
  grid.oncontextmenu = (e) => e.preventDefault();
  $('maskSelect').onchange = () => {
    maskKey = $('maskSelect').value;
    drawMask();
  };
  $('resetMask').onclick = () => {
    if (maskKey) setMask(maskKey, catalog.masks[maskKey].pixels);
  };
  for (const [label, v] of [
    ['熄灭', 0],
    ['半亮', 128],
    ['全亮', 255],
  ]) {
    const b = button(label, () => {
      brush = v;
      for (const el of $('brushes').children) pressed(el, el === b);
    });
    pressed(b, v === brush);
    $('brushes').append(b);
  }
  $('saveMask').onclick = () => {
    if (!maskKey) return;
    const key = maskKey,
      m = catalog.masks[key],
      image = document.createElement('canvas');
    image.width = m.width;
    image.height = m.height;
    const ctx = image.getContext('2d'),
      data = ctx.createImageData(m.width, m.height);
    (maskEdits[key] || m.pixels).forEach((v, i) => data.data.set([v, v, v, 255], 4 * i));
    ctx.putImageData(data, 0, 0);
    image.toBlob((blob) => blob && download(blob, key + '-E.png'));
  };
  $('openMask').onclick = () => $('maskFile').click();
  async function importMask(file, key) {
    const m = catalog.masks[key];
    if (!file || file.type !== 'image/png' || file.size > 1024 * 1024)
      throw Error('请选择小于 1 MiB 的灰度 PNG');
    const png = await createImageBitmap(file, { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
    try {
      if (m.width !== png.width || m.height !== png.height)
        throw Error('蒙版尺寸应为 ' + m.width + ' × ' + m.height);
      const c = document.createElement('canvas');
      c.width = m.width;
      c.height = m.height;
      const ctx = c.getContext('2d');
      ctx.drawImage(png, 0, 0);
      const data = ctx.getImageData(0, 0, c.width, c.height).data;
      const weights = m.pixels.map((v, i) => (v ? Math.round((data[4 * i] * data[4 * i + 3]) / 255) : 0));
      setMask(key, weights);
    } finally {
      png.close();
    }
  }
  $('maskFile').onchange = async (e) => {
    try {
      const file = e.target.files[0];
      if (file && maskKey) {
        await importMask(file, maskKey);
        toast('自亮蒙版已更新，投光不变');
      }
    } catch (error) {
      toast(error.message || '无法读取本地蒙版');
    } finally {
      e.target.value = '';
    }
  };
  function focus(key, pickedMask = '') {
    selected = key;
    if (solo && selected !== solo) {
      solo = key;
      schedule(true);
    }
    const enabled = !!key;
    $('edit').hidden = !enabled;
    $('none').hidden = enabled;
    $('enableAll').hidden = !enabled;
    if (!enabled) return;
    for (const node of $('groups').children) {
      const name = node.dataset.key;
      node.classList.toggle('focus', key === name);
      const on = solo ? name === solo : emission.setting(options(), name).on;
      node.classList.toggle('muted', !on);
      pressed(node.querySelector('.toggle'), on);
    }
    const info = state.fields.find((f) => f.key === key);
    const list = frame().records.filter((o) => o.group === key);
    const pixels = list.reduce((n, r) => n + r.pixels, 0),
      taps = list.reduce((n, r) => n + r.taps, 0);
    $('selected').textContent = info.name;
    $('filter').value = emission.setting(options(), key).filter;
    $('stats').textContent =
      list.length + ' 个来源 · ' + pixels + ' 个自亮像素 · ' + taps + ' 个投光样本';
    fillMasks(list, pickedMask);
    pressed($('solo'), solo === key);
    syncGain();
  }
  function fillSources(previous) {
    const box = $('groups');
    box.replaceChildren();
    for (const f of state.fields) {
      const row = document.createElement('div');
      row.className = 'type';
      row.dataset.key = f.key;
      const label = button('', () => focus(f.key));
      label.className = 'target';
      const dot = document.createElement('i');
      dot.style.backgroundColor = f.color;
      const text = document.createElement('span');
      text.textContent = f.name;
      const role = document.createElement('small');
      const list = frame().records.filter((o) => o.group === f.key);
      const transport = list.some((r) => r.taps),
        surface = list.some((r) => r.pixels);
      role.textContent = surface ? (transport ? '自亮 + 投光' : '只自亮') : '只投光';
      label.append(dot, text, role);
      const toggle = button('', () => {
        const old = solo ? f.key === solo : emission.setting(options(), f.key).on;
        solo = '';
        selected = f.key;
        edit().on = !old;
        focus(f.key);
        schedule(true);
      });
      toggle.className = 'toggle';
      toggle.title = '开启或关闭' + f.name;
      toggle.setAttribute('aria-label', toggle.title);
      toggle.innerHTML = '<svg><use href="#icon-power"/></svg>';
      row.append(label, toggle);
      box.append(row);
    }
    focus(state.fields.some((f) => f.key === previous) ? previous : state.fields[0]?.key || '');
  }
  function reconfigure() {
    sync.forEach((fn) => fn());
    focus(selected);
    schedule(true);
  }
  function recipe(name) {
    const opt = options();
    solo = '';
    opt.lights = {};
    Object.assign(opt, { self: 1, power: 1, bounce: 1, bloom: 0.32, relief: 1 });
    if (name === '仅自亮') Object.assign(opt, { power: 0, bloom: 0 });
    if (name === '仅投光') Object.assign(opt, { self: 0, bloom: 0 });
    if (name === '无泛光') opt.bloom = 0;
    view('lit');
    reconfigure();
  }
  function sourceHint() {
    $('coords').textContent = '320 × 180  /  ' + frame().surfaces + ' 个自亮候选像素';
    $('sample').textContent = state.fields.length ? '点击发光像素选中光源' : '无局部光源';
  }
  async function load(index, fi = 0, preset = null) {
    const ticket = ++sequence,
      previous = active === index ? selected : '';
    const sc = scenes[index],
      fr = sc.frames[fi];
    busy = true;
    $('waiting').textContent = '载入光照数据…';
    $('waiting').hidden = false;
    try {
      const text = $('blob-' + fr.tag).textContent.trim();
      const binary = atob(text),
        bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'));
      const raw = new Uint8Array(await new Response(stream).arrayBuffer());
      if (ticket !== sequence) return;
      const next = emission.unpack(raw, fr, catalog.groups, catalog.masks);
      if (active !== index || !fr.groups.includes(solo)) solo = '';
      state = next;
      fields = null;
      held = false;
      active = index;
      frameIndex = fi;
      if (preset) {
        settings[index] = preset.mix;
        maskEdits = preset.masks || {};
        solo = preset.solo;
        view(preset.view);
        split = preset.split;
        cut = preset.cut;
        $('against').value = preset.against;
      }
      $('name').textContent = sc.chapter + ' · ' + sc.label;
      $('room').textContent = fr.room;
      $('number').textContent = fi + 1 + ' / ' + sc.frames.length;
      $('prev').disabled = $('next').disabled = sc.frames.length < 2;
      Array.from($('scenes').children).forEach((b, i) => pressed(b, i === index));
      sync.forEach((fn) => fn());
      fillSources(preset?.target || previous);
      sourceHint();
      busy = false;
      $('waiting').hidden = true;
      draw();
    } catch (e) {
      if (ticket !== sequence) return;
      console.error(e);
      busy = false;
      $('waiting').textContent = '无法读取光照数据。请用新版 Firefox、Chrome 或 Edge 打开完整文件。';
    }
  }
  function locate(e) {
    const rect = stage.getBoundingClientRect(),
      ratio = (e.clientX - rect.left) / rect.width;
    return {
      x: Math.max(0, Math.min(319, Math.floor(320 * ratio))),
      y: Math.max(0, Math.min(179, Math.floor((180 * (e.clientY - rect.top)) / rect.height))),
      ratio,
    };
  }
  function inspect(e, select = false) {
    if (!state || busy) return;
    const { x, y, ratio } = locate(e);
    if (drag) {
      cut = Math.max(0.025, Math.min(0.975, ratio));
      schedule();
      return;
    }
    const i = (y * 320 + x) * 4,
      tag = state.tags[i],
      tapped = state.tags[i + 3];
    const group = state.fields.find((g) => g.id === (tag || tapped));
    const owner = state.tags[i + 1] + 256 * state.tags[i + 2];
    const record = frame().records.find((o) => o.id === owner);
    const mat = state.material[i];
    $('coords').textContent =
      x + ', ' + y + '   /   ' + (x + frame().origin[0]) + ', ' + (y + frame().origin[1]);
    const role = state.material[i + 1];
    let hint = role & 2 ? '角色 · 保留' : role & 48 ? catalog.materials[mat - 1].name : '未分配表面';
    if (group) {
      hint = group.name + ' · ' + (record?.kind || '投光采样点');
      if (select) {
        focus(group.key, record?.mask);
        if (record?.mask) $('maskPanel').open = true;
        toast('已选中：' + group.name);
      }
    } else if (select) toast('这里没有发光标记，可在「自发光」视图点选。');
    $('sample').textContent = hint;
  }
  stage.onpointermove = (e) => inspect(e);
  stage.onpointerdown = (e) => {
    if (!state || busy) return;
    stage.focus({ preventScroll: true });
    if (e.target.closest('#divider')) {
      drag = true;
      stage.setPointerCapture(e.pointerId);
    }
    inspect(e, true);
  };
  stage.onpointerup = stage.onlostpointercapture = stage.onpointercancel = () => (drag = false);
  stage.onpointerleave = () => {
    if (state && !drag) sourceHint();
  };
  $('compare').onclick = () => {
    split = !split;
    held = false;
    schedule();
  };
  $('against').onchange = () => schedule();
  $('reset').onclick = () => {
    settings[active] = emission.defaults(scene());
    solo = '';
    view('lit');
    reconfigure();
  };
  $('enableAll').onclick = () => {
    solo = '';
    for (const c of Object.values(options().lights)) c.on = true;
    reconfigure();
  };
  $('solo').onclick = () => {
    solo = solo ? '' : selected;
    focus(selected);
    schedule(true);
  };
  $('filter').oninput = () => {
    edit().filter = $('filter').value;
    change('filter');
  };
  $('clearFilter').onclick = () => {
    edit().filter = '#ffffff';
    $('filter').value = '#ffffff';
    change('filter');
  };
  function advance(delta) {
    if (!state || busy) return;
    const n = scene().frames.length;
    load(active, (frameIndex + delta + n) % n);
  }
  $('prev').onclick = () => advance(-1);
  $('next').onclick = () => advance(1);
  window.addEventListener('keydown', (e) => {
    if (!state || busy || ['BUTTON', 'SELECT', 'INPUT'].includes(e.target.tagName)) return;
    if (e.code === 'Space') {
      e.preventDefault();
      held = true;
      schedule();
    }
    if (e.key === 'ArrowLeft') advance(-1);
    if (e.key === 'ArrowRight') advance(1);
  });
  function release() {
    held = false;
    drag = false;
    schedule();
  }
  window.addEventListener('keyup', (e) => {
    if (e.code === 'Space') release();
  });
  window.addEventListener('blur', release);
  function download(blob, filename) {
    const url = URL.createObjectURL(blob),
      link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
  }
  $('download').onclick = () => {
    if (busy || !state) return;
    draw();
    const file = frame().tag + '-' + mode + '.png';
    canvas.toBlob((blob) => blob && download(blob, file));
  };
  function exportPreset() {
    return {
      schema: 'CR-Emission-1',
      scene: scene().key,
      frame: frameIndex,
      view: mode,
      mix: options(),
      target: selected,
      solo,
      split,
      cut,
      against: $('against').value,
      masks: maskEdits,
    };
  }
  $('savePreset').onclick = () => {
    if (busy || !state) return;
    download(
      new Blob([JSON.stringify(exportPreset(), null, 2)], { type: 'application/json' }),
      frame().tag + '-light.json'
    );
  };
  function validate(p) {
    const index = scenes.findIndex((s) => s.key === p?.scene);
    const range = (v, a, b) => Number.isFinite(v) && a <= v && v <= b;
    if (
      index < 0 ||
      p.schema !== 'CR-Emission-1' ||
      !Number.isInteger(p.frame) ||
      !scenes[index].frames[p.frame] ||
      !views.some((v) => v[0] === p.view) ||
      typeof p.split !== 'boolean' ||
      !range(p.cut, 0.025, 0.975) ||
      !['ambient', 'original', 'previous', 'selfOnly', 'flat'].includes(p.against)
    )
      throw Error('Frame');
    const choices = scenes[index].frames[p.frame].groups;
    emission.validateMasks(catalog.masks, p.masks ?? {});
    if (
      ![p.target, p.solo].every((k) => k === '' || choices.includes(k)) ||
      (p.solo && p.target !== p.solo)
    )
      throw Error('Source');
    const o = p.mix;
    if (
      !o ||
      !sliders.every(([k, l, a, b]) => range(o[k], a, b)) ||
      !o.lights ||
      typeof o.lights !== 'object' ||
      Array.isArray(o.lights)
    )
      throw Error('Mix');
    for (const [key, s] of Object.entries(o.lights)) {
      if (
        !catalog.groups.some((g) => g.key === key) ||
        !range(s.gain, 0, 4) ||
        typeof s.on !== 'boolean' ||
        !/^#[0-9a-f]{6}$/i.test(s.filter)
      )
        throw Error('Gain');
    }
    return index;
  }
  $('loadPreset').onclick = () => $('preset').click();
  $('preset').onchange = async (e) => {
    try {
      const file = e.target.files[0];
      if (!file) return;
      if (file.size > 32768) throw Error('Too large');
      const p = JSON.parse(await file.text());
      await load(validate(p), p.frame, p);
      if ($('waiting').hidden) toast('已载入光照预设');
    } catch (e) {
      toast('无法识别这份预设，未更改参数。');
    } finally {
      $('preset').value = '';
    }
  };
  function main() {
    for (const [k, name, hint] of views) {
      if (k === 'surface' || k === 'height') $('views').append(document.createElement('i'));
      const b = button(name, () => view(k));
      b.dataset.mode = k;
      b.title = hint;
      $('views').append(b);
    }
    for (const name of ['仅自亮', '仅投光', '无泛光', '完整']) {
      $('recipes').append(button(name, () => recipe(name)));
    }
    for (const [i, s] of scenes.entries()) {
      const b = button('', () => load(i));
      b.className = 'shot';
      const image = new Image();
      image.alt = '';
      image.src = s.image;
      const caption = document.createElement('span'),
        number = document.createElement('b');
      number.textContent = s.chapter;
      caption.append(number, s.label);
      b.append(image, caption);
      b.title = s.label + ' · ' + s.frames[0].room;
      $('scenes').append(b);
    }
    $('numScenes').textContent =
      scenes.length + ' 个房间 · ' + scenes.reduce((n, s) => n + s.frames.length, 0) + ' 帧';
    view('lit');
    return load(0);
  }
  main();
})();
