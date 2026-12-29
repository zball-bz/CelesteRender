// Use the identical half-float decoder, exposure transform, and optical model
// as the first experiment. All geometric transport comes from the new shaders.
const lightbox8 = (() => {
  const renderer = typeof module !== 'undefined' && module.exports ? require('../resolve.js') : emission;
  const { N } = renderer,
    RGB = 3 * N,
    RGBA = 4 * N;
  const half = Float32Array.from({ length: 31744 }, (_, n) => {
    const e = n >> 10,
      s = n & 1023;
    return e ? (1 + s / 1024) * 2 ** (e - 15) : s * 2 ** -24;
  });
  const srgb = Uint8ClampedArray.from({ length: 65536 }, (_, n) => {
    const x = n / 65535;
    return 255 * (x < 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055);
  });
  function unpack(bytes, frame, db) {
    // V1-compatible prefix: the unused 'flat' slot stores the alternate
    // painted-albedo bounce. Room geometry, material normals and emitters match.
    const size = 6 * RGBA + 2 * RGB * (1 + 3 * db.groups.length);
    if (bytes.length !== size + 2 * RGB * 4 + 4 * RGBA) throw Error('Invalid Core frame');
    const meta = { ...frame, groups: db.groups.map((g) => g.key), records: [] };
    const s = renderer.unpack(bytes.subarray(0, size), meta, db.groups);
    const halfWords = new Uint16Array(bytes.buffer, bytes.byteOffset + size, RGB * 4);
    function layer(j) {
      const result = new Float32Array(RGB);
      for (let i = 0; i < RGB; i++) {
        const word = halfWords[j * RGB + i];
        if (word >= half.length) throw Error('Bad HDR sample');
        result[i] = half[word];
      }
      return result;
    }
    s.fields.forEach((f, j) => {
      f.cross = layer(j);
      f.painted = f.flat;
    });
    s.gate = layer(3);
    const offset = size + 2 * RGB * 4;
    const plane = (j) => bytes.subarray(offset + j * RGBA, offset + (j + 1) * RGBA);
    s.rho = plane(0);
    s.covered = s.receivers.filter((p) => s.rho[p * 4 + 3]);
    if (s.covered.length) s.fillBase = s.albedo.slice();
    s.layers = [plane(1), plane(2), plane(3)];
    return s;
  }
  function evaluate(s, opt) {
    if (s.selfGain !== opt.visible) {
      const a = renderer.evaluate(s, { self: opt.visible, power: 0, lights: {}, relief: 1, bounce: 0 });
      s.own = a.surface;
      s.optics = a.glow;
      s.selfGain = opt.visible;
    }
    const direct = new Float32Array(RGB),
      bounce = new Float32Array(RGB),
      cross = new Float32Array(RGB);
    for (const source of s.fields) {
      const gain = opt[source.key];
      if (gain === 0) continue;
      for (let j = 0; j < RGB; j++) {
        direct[j] += source.direct[j] * gain;
        bounce[j] +=
          gain * opt.bounce * (source.indirect[j] * opt.rho + source.painted[j] * (1 - opt.rho));
        cross[j] += source.cross[j] * gain * opt.bounce;
      }
    }
    return { surface: s.own, glow: s.optics, direct, bounce, cross };
  }
  function display(s, opt, mode = 'lit', a = null) {
    if (mode === 'original') return s.original;
    if (mode === 'previous') return s.previous;
    if (mode === 'rho' || mode === 'far' || mode === 'mid' || mode === 'near') {
      const plane = mode === 'rho' ? s.rho : s.layers[['far', 'mid', 'near'].indexOf(mode)];
      const screen = new Uint8ClampedArray(plane);
      for (let i = 0; i < RGBA; i += 4) {
        if (mode !== 'rho' && !plane[i + 3]) {
          screen[i] = 11;
          screen[i + 1] = 14;
          screen[i + 2] = 18;
        }
        screen[i + 3] = 255;
      }
      return screen;
    }
    if (!a) a = evaluate(s, opt);
    if (mode === 'aperture' || mode === 'return') {
      const values = mode === 'aperture' ? s.gate : a.cross;
      const factor = mode === 'aperture' ? 24 * opt.environment : 80;
      const img = new Uint8ClampedArray(RGBA);
      for (let p = 0; p < N; p++) {
        const j = p * 3,
          i = p * 4;
        const peak = Math.max(values[j], values[j + 1], values[j + 2]);
        const k = (factor * 65535) / (1 + factor * peak);
        for (let c = 0; c < 3; c++) img[i + c] = srgb[Math.round(values[j + c] * k)];
        img[i + 3] = 255;
      }
      return img;
    }
    // The shared resolver multiplies its linear base by the scalar ambient.
    // Supply a separate, visibility-weighted base for this term only. Neither
    // reflection coefficients, artwork nor the already traced D/B/E change.
    if (s.fillBase && opt.ambient > 0 && opt.ambient < 1) {
      const amount = Math.min(1, (1 - opt.ambient) / opt.ambient);
      for (const p of s.covered) {
        const visibility = 1 - (s.rho[4 * p + 3] / 255) * amount;
        for (let j = 3 * p; j < 3 * p + 3; j++) s.fillBase[j] = s.albedo[j] * visibility;
      }
      return renderer.resolve({ ...s, albedo: s.fillBase }, opt, mode, a);
    }
    return renderer.resolve(s, opt, mode, a);
  }
  return { unpack, evaluate, display };
})();
if (typeof module !== 'undefined' && module.exports) module.exports = lightbox8;
