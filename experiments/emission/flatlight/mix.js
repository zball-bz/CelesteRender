// The XY solve is linear. Change source strength without moving a single ray.
// The display curve comes last, after the optional lens redistribution.
const flatLight = (() => {
  'use strict';
  const W = 320, H = 180, N = W * H, C = N * 3;
  const half = Float32Array.from({length: 0x7c00}, (_, h) => {
    const e = h >> 10, s = h & 1023;
    return e ? (1 + s / 1024) * 2 ** (e - 15) : s * 2 ** -24;
  });
  const srgb = Uint8ClampedArray.from({length: 65536}, (_, i) => {
    const x = i / 65535;
    return 255 * (x <= .0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - .055);
  });
  function unpack(bytes) {
    if (bytes.length !== C * 15 + N * 2) throw Error('Invalid XY data length');
    const fixed = i => bytes.subarray(i*C, (i+1)*C);
    const words = new Uint16Array(bytes.buffer, bytes.byteOffset + 5*C + 2*N, 5*C);
    function field(j) {
      const values = new Float32Array(C);
      for (let i = 0; i < C; ++i) {
        const h = words[j*C+i];
        if (h >= half.length) throw Error('Invalid HDR sample');
        values[i] = half[h];
      }
      return values;
    }
    return {
      art: fixed(0), off: fixed(1), uniform: fixed(2), unblocked: fixed(3), sources: fixed(4),
      actor: bytes.subarray(5*C, 5*C+N), edge: bytes.subarray(5*C+N, 5*C+2*N),
      emission: field(0), local: field(1), localB: field(2), added: field(3), addedB: field(4)
    };
  }
  function kernel(radius, sigma) {
    const k = Float32Array.from({length: 2*radius+1}, (_, i) =>
      Math.exp(-.5 * ((i-radius)/sigma) ** 2));
    const sum = k.reduce((a,b) => a+b);
    return k.map(x => x/sum);
  }
  const kernels = [[kernel(4,1.65),.7], [kernel(11,4.75),.3]];
  function scatter(rgb, strength) {
    const high = new Float32Array(C), scratch = new Float32Array(C);
    for (let i = 0; i < C; i += 3) {
      const p = Math.max(rgb[i], rgb[i+1], rgb[i+2]);
      if (p <= 1) continue;
      for (let c = i; c < i+3; c++) {
        high[c] = rgb[c] * (1-1/p) * strength;
        rgb[c] -= high[c];
      }
    }
    for (const [k, share] of kernels) {
      const r = k.length >> 1;
      scratch.fill(0);
      for (let j = -r; j <= r; ++j) {
        const a = k[r+j];
        for (let y = 0; y < H; y++) {
          const end = 3 * (y*W + Math.min(W,W-j));
          for (let c = 3*(y*W+Math.max(0,-j)); c < end; c++)
            scratch[c] += a * high[c+3*j];
        }
      }
      for (let j = -r; j <= r; ++j) {
        const a = k[r+j] * share, offset = 3*j*W;
        const end = Math.min(C,C-offset);
        for (let c = Math.max(0,-offset); c < end; c++) rgb[c] += a * scratch[c+offset];
      }
    }
  }
  function display(d, {power=1, bounce=1, ev=0, bloom=0, layer='full'} = {}) {
    const v = new Float32Array(C);
    const gain = 2 ** ev;
    for (let i = 0; i < C; i++) {
      const D = d.local[i] + power*d.added[i];
      const B = d.localB[i] + power*d.addedB[i];
      v[i] = gain * (layer === 'reflection' ? B*4 : d.emission[i]+D+bounce*B);
    }
    if (bloom) scatter(v, bloom);
    const out = new Uint8ClampedArray(C);
    for (let i = 0; i < C; i += 3) {
      if (d.actor[i/3] && layer === 'full') {
        out[i] = d.art[i]; out[i+1] = d.art[i+1]; out[i+2] = d.art[i+2];
        continue;
      }
      const p = Math.max(v[i], v[i+1], v[i+2]);
      if (!p) continue;
      let ratio = 1, mix = 0;
      if (p < .075) {
        const t = p/.075;
        ratio = t**(-.47) * (.53+.47*t);
      } else if (p > .60) {
        ratio = (.60+.40*(p-.60)/(.40+p-.60))/p;
        const t = Math.min(1, Math.max(0, (p-1)/4));
        mix = .44*t*t*(3-2*t);
      }
      for (let c = i; c < i+3; c++) {
        const x = v[c], h = Math.max(0, x-.60);
        const channel = Math.min(.60,x) + .40*h/(.40+h);
        const y = ratio*x*(1-mix) + mix*channel;
        out[c] = srgb[Math.min(65535, Math.max(0, Math.round(y*65535)))];
      }
    }
    return out;
  }
  function countDark(d, pixels) {
    let n = 0;
    for (let i = 0; i < N; i++)
      if (d.edge[i] && Math.max(pixels[3*i], pixels[3*i+1], pixels[3*i+2]) <= 8) n++;
    return n;
  }
  return {unpack, display, countDark, W, H};
})();
if (typeof module !== 'undefined') module.exports = flatLight;
