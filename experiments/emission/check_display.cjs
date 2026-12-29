// Validate actual browser resolve code without a browser or the game.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'),
  path = require('node:path'),
  zlib = require('node:zlib');
const engine = require('./resolve.js');
const dir = process.argv[2];
const db = JSON.parse(fs.readFileSync(path.join(dir, 'catalog.json'), 'utf8'));
const stats = {
  frames: 0,
  protectedPixels: 0,
  unchangedWhenOff: 0,
  zeroSourceFrames: 0,
  maskApplications: 0,
  sharedLanternPixels: 0,
  onlyVisible: 0,
  onlyWorld: 0,
};
const identical = (a, b) =>
  Buffer.from(a.buffer, a.byteOffset, a.byteLength).equals(
    Buffer.from(b.buffer, b.byteOffset, b.byteLength)
  );
const zero = (a) => !a.some((v) => v !== 0);
for (const scene of db.scenes)
  for (const frame of scene.frames) {
    const bytes = zlib.inflateSync(fs.readFileSync(path.join(dir, frame.tag + '.deflate')));
    const s = engine.unpack(new Uint8Array(bytes), frame, db.groups, db.masks);
    const opt = engine.defaults(scene);
    const fields = engine.evaluate(s, opt);
    const result = engine.resolve(s, opt, 'lit', fields);
    const off = { ...opt, ambient: 1, self: 0, power: 0 };
    const noLight = engine.evaluate(s, off);
    assert(zero(noLight.surface) && zero(noLight.direct) && zero(noLight.bounce) && zero(noLight.glow));
    assert(
      identical(engine.resolve(s, off, 'lit', noLight), s.original),
      frame.tag + ' zero-light drift'
    );
    stats.unchangedWhenOff += engine.N;
    const fogless = engine.evaluate(s, { ...opt, bloom: 0 });
    assert(identical(fogless.direct, fields.direct) && identical(fogless.bounce, fields.bounce));
    assert(
      engine
        .resolve(s, { ...opt, bloom: 0 }, 'glow', fogless)
        .every((v, i) => (i % 4 === 3 ? v === 255 : v === 0))
    );
    const self = engine.evaluate(s, { ...opt, power: 0 });
    assert(identical(self.surface, fields.surface) && identical(self.glow, fields.glow));
    assert(zero(self.direct) && zero(self.bounce));
    const world = engine.evaluate(s, { ...opt, self: 0 });
    assert(zero(world.surface) && zero(world.glow));
    assert(identical(world.direct, fields.direct) && identical(world.bounce, fields.bounce));
    const flat = engine.evaluate(s, { ...opt, relief: 0 });
    assert(identical(flat.bounce, fields.bounce) && identical(flat.direct, fields.flat));
    for (let p = 0; p < engine.N; p++) {
      if (s.material[4 * p + 1] & 2) {
        const j = 4 * p;
        assert(!s.tags[j]);
        for (let k = 0; k < 4; k++)
          assert.equal(result[j + k], s.original[j + k], frame.tag + ' player affected');
        stats.protectedPixels++;
      }
    }
    if (!frame.groups.length) {
      assert(zero(fields.surface) && zero(fields.direct) && zero(fields.bounce) && zero(fields.glow));
      assert(identical(result, s.original));
      stats.zeroSourceFrames++;
    }
    for (const g of s.fields) {
      if (g.key !== 'decor' && g.key !== 'player') continue;
      const lights = Object.fromEntries(
        s.fields.map((h) => [h.key, { gain: 1, on: g.key === h.key, filter: '#ffffff' }])
      );
      const one = engine.evaluate(s, { ...opt, lights });
      if (g.key === 'decor') {
        assert(!zero(one.surface) && zero(one.direct) && zero(one.bounce));
        stats.onlyVisible++;
      } else {
        assert(zero(one.surface) && zero(one.glow) && !zero(one.direct));
        stats.onlyWorld++;
      }
    }
    if (s.bindings.length) {
      const masks = {};
      for (const link of s.bindings) masks[link.key] = link.original.map(() => 0);
      const edit = engine.evaluate(s, { ...opt, masks: engine.validateMasks(db.masks, masks) });
      assert(identical(edit.direct, fields.direct) && identical(edit.bounce, fields.bounce));
      for (const link of s.bindings) {
        for (const [i] of link.slots) {
          assert(fields.surface[i] + fields.surface[i + 1] + fields.surface[i + 2] > 0);
          assert.equal(edit.surface[i] + edit.surface[i + 1] + edit.surface[i + 2], 0);
        }
        stats.maskApplications++;
      }
      if (scene.key === 'lanterns') {
        const lamps = s.bindings.filter((link) => link.key.startsWith('ResortLantern-'));
        assert.equal(lamps.length, 3);
        for (const link of lamps) {
          assert.equal(link.slots.length, 16);
          stats.sharedLanternPixels += link.slots.length;
        }
        const key = lamps[0].key;
        assert.throws(() => engine.validateMasks(db.masks, { [key]: Array(25).fill(255) }));
      }
    }
    stats.frames++;
  }
assert.throws(() => engine.validateMasks(db.masks, { 'not-a-key': [0] }));
console.log(JSON.stringify(stats));
