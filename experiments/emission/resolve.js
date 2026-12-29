// CPU display stage shared by the offline file and the regression runner.
// The costly visibility and one-bounce transport layers are linear Vulkan outputs.
const emission = (() => {
  'use strict';
  const W = 320,
    H = 180,
    N = W * H,
    RGB = N * 3,
    RGBA = N * 4;
  const linear = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  const encode = (v) => (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055);
  const half = Float32Array.from({ length: 0x7c00 }, (_, i) => {
    const e = i >> 10,
      m = i & 1023;
    return e ? (1 + m / 1024) * 2 ** (e - 15) : m * 2 ** -24;
  });
  const srgb = Uint8ClampedArray.from({ length: 65536 }, (_, j) => 255 * encode(j / 65535));
  const clamp = (value) => Math.max(0, Math.min(1, value));
  const color = (value) => srgb[Math.round(65535 * clamp(value))];
  function unpack(bytes, frame, groups, masks = {}) {
    const expected = 6 * RGBA + 2 * RGB * (1 + frame.groups.length * 3);
    if (bytes.byteLength !== expected) throw Error('Unexpected light field size');
    const plane = (n) => bytes.subarray(n * RGBA, (n + 1) * RGBA);
    const [art, gi, bg, response, material, tags] = [0, 1, 2, 3, 4, 5].map(plane);
    const raw = new Uint16Array(
      bytes.buffer,
      bytes.byteOffset + 6 * RGBA,
      (bytes.byteLength - 6 * RGBA) / 2
    );
    function layer(i) {
      const result = new Float32Array(RGB);
      for (let j = 0; j < RGB; ++j) {
        const u = raw[i * RGB + j];
        if (u >= half.length) throw Error('Not a nonnegative linear field');
        result[j] = half[u];
      }
      return result;
    }
    function over(fore) {
      const c = new Uint8ClampedArray(RGBA);
      for (let i = 0; i < RGBA; i += 4) {
        const uncovered = 1 - fore[i + 3] / 255;
        for (let k = 0; k < 3; ++k) c[i + k] = fore[i + k] + bg[i + k] * uncovered;
        c[i + 3] = 255;
      }
      return c;
    }
    const original = over(art),
      previous = over(gi),
      albedo = new Float32Array(RGB);
    const visible = layer(0);
    const fields = frame.groups.map((key, i) => {
      const group = groups.find((g) => g.key === key);
      if (!group) throw Error('Missing light type');
      return { ...group, direct: layer(1 + i * 3), flat: layer(2 + i * 3), indirect: layer(3 + i * 3) };
    });
    const emitters = [],
      receivers = [];
    for (let p = 0; p < N; ++p) {
      const m = p * 4,
        j = p * 3;
      for (let k = 0; k < 3; ++k) albedo[j + k] = linear(original[m + k] / 255);
      if (tags[m]) emitters.push(p);
      if (material[m + 1] & 48) receivers.push(p);
    }
    const bindings = [];
    for (const rec of frame.records) {
      if (!rec.mask || !Object.hasOwn(masks, rec.mask)) continue;
      const def = masks[rec.mask],
        slots = [];
      for (let y = 0; y < def.height; y++)
        for (let x = 0; x < def.width; x++) {
          const uv = x + y * def.width,
            p = rec.xy[0] + x + (rec.xy[1] + y) * W;
          if (!def.pixels[uv] || tags[4 * p + 1] + 256 * tags[4 * p + 2] !== rec.id) continue;
          slots.push([p * 3, uv]);
        }
      bindings.push({ key: rec.mask, original: def.pixels, slots });
    }
    return {
      original,
      previous,
      albedo,
      visible,
      fields,
      response,
      material,
      tags,
      emitters,
      receivers,
      frame,
      bindings,
    };
  }

  // Separable screen-space optics. This function has no access to the incident
  // light field. A bright non-emitting pixel cannot seed a halo.
  function blur(source, radius, sigma) {
    const weights = [];
    let sum = 0;
    for (let i = -radius; i <= radius; i++) {
      const k = Math.exp(-0.5 * (i / sigma) ** 2);
      weights.push(k);
      sum += k;
    }
    for (let i = 0; i < weights.length; i++) weights[i] /= sum;
    let a = source;
    for (const step of [1, W]) {
      const b = new Float32Array(RGB);
      for (let p = 0; p < N; ++p) {
        const j = p * 3;
        if (!a[j] && !a[j + 1] && !a[j + 2]) continue;
        const pos = step === 1 ? p % W : Math.floor(p / W);
        const end = step === 1 ? W : H;
        for (let i = Math.max(-radius, -pos); i <= Math.min(radius, end - 1 - pos); i++) {
          const c = j + 3 * i * step,
            w = weights[i + radius];
          b[c] += a[j] * w;
          b[c + 1] += a[j + 1] * w;
          b[c + 2] += a[j + 2] * w;
        }
      }
      a = b;
    }
    return a;
  }
  function halo(input) {
    const bright = new Float32Array(RGB);
    for (let j = 0; j < RGB; j += 3) {
      const peak = Math.max(input[j], input[j + 1], input[j + 2]);
      if (peak <= 0.62) continue;
      const ratio = (peak - 0.62) / peak;
      for (let k = 0; k < 3; k++) bright[j + k] = input[j + k] * ratio;
    }
    const close = blur(bright, 4, 1.65),
      wide = blur(bright, 11, 4.75);
    for (let j = 0; j < RGB; j++) close[j] = 0.7 * close[j] + 0.3 * wide[j];
    return close;
  }
  function defaults(scene) {
    return { ambient: scene.ambient, self: 1, power: 1, bounce: 1, bloom: 0.32, relief: 1, lights: {} };
  }
  function setting(options, key) {
    return options.lights[key] || { gain: 1, filter: '#ffffff', on: true };
  }
  function evaluate(s, options) {
    const surface = new Float32Array(RGB),
      direct = new Float32Array(RGB);
    const flat = new Float32Array(RGB),
      bounce = new Float32Array(RGB);
    const optics = [];
    for (const f of s.fields) {
      const control = setting(options, f.key);
      const gain = control.on ? control.gain : 0;
      if (!gain) continue;
      const tint = control.filter
        .slice(1)
        .match(/../g)
        .map((x) => linear(parseInt(x, 16) / 255));
      const world = tint.map((c) => c * gain * options.power);
      const here = tint.map((c) => c * gain * options.self);
      optics.push(f.key, ...here);
      for (const p of s.emitters) {
        if (s.tags[p * 4] !== f.id) continue;
        for (let k = 0; k < 3; k++) surface[3 * p + k] = s.visible[3 * p + k] * here[k];
      }
      for (const p of s.receivers) {
        for (let k = 0; k < 3; k++) {
          const i = 3 * p + k;
          const planar = f.flat[i] * world[k];
          direct[i] += planar + (f.direct[i] * world[k] - planar) * options.relief;
          flat[i] += planar;
          bounce[i] += f.indirect[i] * world[k] * options.bounce;
        }
      }
    }
    // Object-space E masks shape only the emitter's visible core. They must
    // not multiply its integrated transport power or reveal covered pixels.
    for (const b of s.bindings) {
      const edited = options.masks?.[b.key];
      if (!edited) continue;
      optics.push(b.key, ...edited);
      for (const [j, uv] of b.slots) {
        const scale = edited[uv] / b.original[uv];
        for (let k = 0; k < 3; k++) surface[j + k] *= scale;
      }
    }
    const key = optics.join('|');
    if (s.cacheKey !== key) {
      s.halo = halo(surface);
      s.cacheKey = key;
    }
    return { surface, direct, flat, bounce, glow: s.halo };
  }

  function visualize(s, a, mode, bloom) {
    const result = new Uint8ClampedArray(RGBA);
    const factor = { surface: 1, direct: 2, bounce: 80, glow: 3 * bloom }[mode];
    for (let p = 0; p < N; ++p) {
      const i = 4 * p,
        j = 3 * p;
      result[i + 3] = 255;
      if (factor !== undefined) {
        const v = a[mode],
          peak = Math.max(v[j], v[j + 1], v[j + 2]);
        const scale = factor / (1 + factor * peak);
        for (let k = 0; k < 3; k++) result[i + k] = color(v[j + k] * scale);
      } else if (mode === 'taps') {
        if (s.tags[i + 3]) {
          const f = s.fields.find((g) => g.id === s.tags[i + 3]);
          for (let k = 0; k < 3; k++) result[i + k] = parseInt(f.color.slice(1 + k * 2, 3 + k * 2), 16);
        } else if (s.material[i + 1] & 1) result.set([28, 31, 40], i);
        else if (s.tags[i]) result.set([46, 50, 65], i);
      } else if (s.material[i + 1] & 48) {
        if (mode === 'normal') {
          const nx = (s.response[i] - 128) / 127,
            ny = (s.response[i + 1] - 128) / 127;
          result[i] = s.response[i];
          result[i + 1] = s.response[i + 1];
          result[i + 2] = 127.5 * (1 + Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny)));
        } else {
          const v =
            mode === 'height'
              ? s.response[i + 2]
              : mode === 'rough'
                ? s.response[i + 3]
                : s.material[i + 1] & 16
                  ? s.material[i + 2]
                  : 29;
          result[i] = result[i + 1] = result[i + 2] = v;
        }
      }
    }
    return result;
  }

  function resolve(s, opt, mode = 'lit', a = null) {
    if (mode === 'original') return s.original;
    if (mode === 'previous') return s.previous;
    if (!a) a = evaluate(s, opt);
    if (!['lit', 'ambient', 'selfOnly', 'flat'].includes(mode)) return visualize(s, a, mode, opt.bloom);
    const result = s.original.slice();
    const world = mode === 'lit' || mode === 'flat';
    const self = mode !== 'ambient';
    const direct = mode === 'flat' ? a.flat : a.direct;
    for (let p = 0; p < N; ++p) {
      const i = p * 4,
        j = p * 3,
        flags = s.material[i + 1];
      // An optical halo can cross a silhouette, but never changes the player artwork.
      if (flags & 2) continue;
      const active = flags & 48 || s.tags[i];
      if (!active && (!world || !opt.bloom || !(a.glow[j] || a.glow[j + 1] || a.glow[j + 2]))) continue;
      for (let k = 0; k < 3; k++) {
        const q = j + k,
          base = s.albedo[q] * (active ? opt.ambient : 1);
        let light = self ? a.surface[q] : 0;
        if (world) light += direct[q] + a.bounce[q] + opt.bloom * a.glow[q];
        const room = Math.max(0.00001, 1 - base);
        result[i + k] = color(base + room * -Math.expm1(-light / room));
      }
    }
    return result;
  }
  function validateMasks(catalog, edits) {
    if (!edits || typeof edits !== 'object' || Array.isArray(edits)) throw Error('Mask data');
    for (const [key, grid] of Object.entries(edits)) {
      if (!Object.hasOwn(catalog, key)) throw Error('Mask not found');
      const def = catalog[key];
      if (
        !Array.isArray(grid) ||
        grid.length !== def.pixels.length ||
        grid.some((v, i) => !Number.isInteger(v) || v < 0 || v > 255 || (!def.pixels[i] && v !== 0))
      )
        throw Error('Mask outside sprite');
    }
    return edits;
  }
  return { W, H, N, unpack, evaluate, resolve, defaults, setting, validateMasks };
})();
if (typeof module !== 'undefined' && module.exports) module.exports = emission;
