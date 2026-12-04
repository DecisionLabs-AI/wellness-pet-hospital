// Paw favicons: teal for Data Operations and the login page, purple for Management / CRM. SVG + PNG + Apple touch.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');
const links = (n) => [`favicon-${n}.svg?v=paw1`, `favicon-${n}-32.png?v=paw1`, `apple-touch-icon-${n}.png?v=paw1`];

test('every page template declares its paw favicon set', () => {
  for (const [file, set] of [['app/static/index.html', 'ops'], ['app/portal.py', 'ops'], ['app/static/portal.html', 'portal']]) {
    const html = read(file);
    for (const href of links(set)) assert.ok(html.includes(`/static/${href}`), `${file}: ${href}`);
    assert.match(html, /rel="icon" type="image\/svg\+xml"[\s\S]*rel="icon" type="image\/png" sizes="32x32"[\s\S]*rel="apple-touch-icon"/);
  }
});

test('icons exist, reuse the sidebar paw and use the theme colours', () => {
  const paw = 'M9 10a5 5 0 0 1 5 5v3.5a3.5 3.5 0 0 1-6.84 1.045Q6.52 17.48 4.46 16.84A3.5 3.5 0 0 1 5.5 10Z';
  assert.ok(read('app/static/portal.html').includes(paw), 'sidebar paw');
  for (const [n, colour] of [['ops', '#0f9187'], ['portal', '#6d28d9']]) {
    const svg = read(`app/static/favicon-${n}.svg`);
    assert.ok(svg.includes(paw) && svg.includes(`fill="${colour}"`) && svg.includes('stroke="#fff"'), n);
    for (const [png, size] of [[`favicon-${n}-32.png`, 32], [`apple-touch-icon-${n}.png`, 180]]) {
      const buf = fs.readFileSync(path.join(root, 'app/static', png));
      assert.equal(buf.readUInt32BE(16), size, png); assert.equal(buf.readUInt32BE(20), size, png);
    }
  }
});
