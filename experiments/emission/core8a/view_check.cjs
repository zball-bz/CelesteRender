// Run the same linear mix as the viewer, using its actual embedded byte streams.
const fs = require('node:fs'),
  path = require('node:path'),
  zlib = require('node:zlib');
const assert = require('node:assert/strict'),
  crypto = require('node:crypto');
const engine = require('./mix.js');
const root = process.argv[2],
  work = process.argv[3];
const html = fs.readFileSync(path.join(root, 'Core8A.html'), 'utf8');
const db = JSON.parse(html.match(/id="db">([^<]+)<\/script>/)[1]);
const plan = JSON.parse(fs.readFileSync(path.join(work, 'checks.json'), 'utf8'));
const equal = (a, b) =>
  Buffer.from(a.buffer, a.byteOffset, a.byteLength).equals(
    Buffer.from(b.buffer, b.byteOffset, b.byteLength)
  );
const stats = { covered: 0, actorPixels: 0, offPixels: 0, output: 0 };
for (const s of db.scenes)
  for (const f of s.frames) {
    const head = 'id="data-' + f.tag + '">';
    const index = html.indexOf(head);
    assert(index >= 0);
    const encoded = html.slice(index + head.length, html.indexOf('</script>', index));
    const bytes = zlib.inflateSync(Buffer.from(encoded, 'base64'));
    const item = plan[f.tag];
    assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'), item.sha);
    const state = engine.unpack(new Uint8Array(bytes), f, db);
    const scaled = (p) => ({ ...db.defaults, ...db.presets[p] });
    const off = engine.display(state, scaled('off'));
    assert(equal(off, state.original), f.tag + ' modified unlit art');
    stats.offPixels += 320 * 180;
    const lit = engine.evaluate(state, db.defaults);
    const legacy = engine.evaluate(state, { ...db.defaults, rho: 0 });
    const rendered = engine.display(state, db.defaults, 'lit', lit);
    for (let p = 0; p < 320 * 180; p++) {
      const start = p * 4;
      if (state.material[start + 1] & 2) {
        for (let k = 0; k < 4; k++) assert.equal(rendered[start + k], state.original[start + k], f.tag);
        stats.actorPixels++;
      }
    }
    for (const arr of ['direct', 'surface', 'glow']) assert(equal(lit[arr], legacy[arr]));
    const bare = engine.evaluate(state, scaled('self'));
    assert(equal(lit.surface, bare.surface) && equal(lit.glow, bare.glow));
    for (const job of item.jobs) {
      const opt = { ...db.defaults, ...job.controls };
      const result = engine.display(state, opt, job.mode);
      fs.writeFileSync(path.join(work, f.tag + '-' + job.label + '.js'), result);
      stats.output++;
    }
    stats.covered++;
  }
console.log(JSON.stringify(stats));
