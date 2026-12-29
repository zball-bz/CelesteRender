// Render the same display transform used by file://. No graphics context or network.
const fs = require('node:fs'),
  path = require('node:path'),
  zlib = require('node:zlib');
const renderer = require('./resolve.js');
const dir = path.resolve(process.argv[2]),
  dest = path.resolve(process.argv[3]);
const catalog = JSON.parse(fs.readFileSync(path.join(dir, 'catalog.json'), 'utf8'));
const views = [
  'lit',
  'original',
  'previous',
  'ambient',
  'surface',
  'direct',
  'bounce',
  'glow',
  'flat',
  'taps',
  'normal',
];
const tasks = process.argv[4]
  ? JSON.parse(fs.readFileSync(process.argv[4], 'utf8'))
  : catalog.scenes.map((s) => ({ key: s.key, frame: 0, views, id: s.key }));
let state = null;
for (const task of tasks) {
  const scene = catalog.scenes.find((s) => s.key === task.key);
  const frame = scene.frames[task.frame];
  if (state?.frame !== frame) {
    const raw = zlib.inflateSync(fs.readFileSync(path.join(dir, frame.tag + '.deflate')));
    state = renderer.unpack(new Uint8Array(raw), frame, catalog.groups, catalog.masks);
  }
  const opt = task.preset ? { ...task.preset.mix, masks: task.preset.masks } : renderer.defaults(scene);
  if (task.preset?.solo) {
    for (const { key } of state.fields) {
      opt.lights[key] = { ...renderer.setting(opt, key), on: key === task.preset.solo };
    }
  }
  const fields = renderer.evaluate(state, opt);
  for (const mode of task.views) {
    const result = renderer.resolve(state, opt, mode, fields);
    fs.writeFileSync(path.join(dest, task.id + '-' + mode + '.rgba'), result);
  }
}
