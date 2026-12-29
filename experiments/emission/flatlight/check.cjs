// Verify the actual embedded bytes and browser mix against native display passes.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const zlib = require('node:zlib');
const repo = path.resolve(__dirname, '../../..');
const file = fs.readFileSync(path.join(repo, 'out/flatlight/FlatLight.html'), 'utf8');
const db = JSON.parse(file.match(/id="catalog">([^<]+)<\/script>/)[1]);
const engine = require('./mix.js');
const n = engine.W * engine.H;
const options = [{}, {bloom:db.bloom}, {power:0}];
let peak = 0, delta = 0, count = 0, actors = 0;
const code = fs.readFileSync(path.join(__dirname, 'mix.js'), 'utf8').replaceAll('\r\n','\n');
assert(file.replaceAll('\r\n','\n').includes(code), 'Rebuild the viewer after changing mix.js');
for (const s of db.scenes) {
  const head = 'id="data-'+s.tag+'">';
  const offset = file.indexOf(head);
  assert(offset >= 0);
  const encoded = file.slice(offset+head.length, file.indexOf('</script>',offset));
  const frame = engine.unpack(zlib.inflateSync(Buffer.from(encoded, 'base64')));
  assert.equal(engine.countDark(frame,frame.off),s.previous);
  assert.equal(frame.edge.reduce((a,b)=>a+b),s.edges);
  const reference = fs.readFileSync(path.join(repo, 'build/flatlight/results', s.tag+'.check'));
  assert.equal(reference.length, options.length*n*3);
  for (const [index,opt] of options.entries()) {
    const pixels = engine.display(frame,opt);
    for (let i=0; i<3*n; i++) {
      const diff = Math.abs(pixels[i]-reference[index*n*3+i]);
      peak = Math.max(peak,diff);
      delta += diff;
      count++;
      if (frame.actor[Math.floor(i/3)]) {
        assert.equal(pixels[i],frame.art[i]);
        actors++;
      }
    }
  }
}
assert(peak <= 1, 'Viewer/GPU difference: '+peak);
console.log({scenes:db.scenes.length, views:db.scenes.length*options.length,
             samples:count, protectedPixels:actors/3, maxError:peak, meanError:delta/count});
