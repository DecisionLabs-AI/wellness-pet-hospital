// Real Chrome (CDP 9333) against a running app: ML Observability → Model Health & Lifecycle Monitoring.
// Usage: node scripts/verify_model_health_browser.mjs <out_dir> [port]. Read-only (GET requests only).
import fs from 'node:fs';
const [out, port = '8014'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400 && !m.params.response.url.endsWith('favicon.ico')) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url);
  if (m.method === 'Network.requestWillBeSent' && m.params.request.method !== 'GET' && !m.params.request.url.endsWith('/login')) problems.push('WRITE ' + m.params.request.method + ' ' + m.params.request.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 40000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
const report = {};
for (const width of [1440, 820]) {
  await send('Emulation.setDeviceMetricsOverride', { width, height: 950, deviceScaleFactor: 1, mobile: false });
  if (width === 1440) {
    await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
    await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(400);
    await ev(`document.querySelector('.login-submit').click(); true`);
    await until(`location.pathname === '/' && !!document.querySelector('[data-page="observability"]')`); await sleep(1500);
    await ev(`document.querySelector('[data-page="observability"]').click(); true`);
    await until(`!!document.querySelector('#observabilityContent .mh')`); await sleep(800);
  }
  await sleep(500);
  report[width] = await ev(`(() => {
    const mh = document.querySelector('.mh'), box = e => { const r = e.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y + scrollY), w: Math.round(r.width), h: Math.round(r.height) }; };
    const titles = [...document.querySelectorAll('#observabilityContent h3')].map(h => h.textContent);
    return { ops: mh.querySelector('.mh-ops').className, opsTitle: mh.querySelector('.mh-ops-head strong').textContent,
      opsColor: getComputedStyle(mh.querySelector('.mh-ops-head strong')).color, opsText: mh.querySelector('.mh-ops-head p').textContent,
      tiles: [...mh.querySelectorAll('.mh-ops-tiles div')].map(d => d.innerText.replace(/\\s+/g, ' ')),
      rows: [...mh.querySelectorAll('.mh-rows li')].map(li => [li.querySelector('span').textContent, li.querySelector('b').textContent, getComputedStyle(li.querySelector('b')).color]),
      outcome: mh.querySelector('.mh-outcomes-head').innerText.replace(/\\s+/g, ' '), bar: mh.querySelector('.mh-progress i').style.width,
      outcomeTiles: [...mh.querySelectorAll('.mh-outcomes .mh-tiles div')].map(d => d.innerText.replace(/\\s+/g, ' ')),
      detailsOpen: mh.querySelector('.mh-details').open, titles,
      duplicateHealth: titles.filter(t => /Feature and model health|Model Health/.test(t)),
      pageScrollX: document.documentElement.scrollWidth > innerWidth, sectionBox: box(mh) };
  })()`);
  const b = report[width].sectionBox;
  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: Math.max(0, b.y - 10), width, height: b.h + 20, scale: 1 } });
  fs.writeFileSync(`${out}/model-lifecycle-${width}.png`, Buffer.from(shot.result.data, 'base64'));
}
// Open the definition disclosure and capture it too.
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 950, deviceScaleFactor: 1, mobile: false }); await sleep(400);
report.details = await ev(`(() => { const d = document.querySelector('.mh-details'); d.open = true; return { headings: [...d.querySelectorAll('h5')].map(h => h.textContent), pills: d.querySelectorAll('.ml-pill.ok').length, rows: d.querySelectorAll('dl div').length }; })()`);
await sleep(300); { const b = await ev(`(() => { const r = document.querySelector('.mh-details').getBoundingClientRect(); return { y: Math.round(r.y + scrollY), h: Math.round(r.height) }; })()`);
  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: b.y - 10, width: 1440, height: b.h + 20, scale: 1 } });
  fs.writeFileSync(`${out}/model-lifecycle-details.png`, Buffer.from(shot.result.data, 'base64')); }
const api = await ev(`fetch('/api/ml-observability').then(r => r.json()).then(d => ({ status: d.model_health.status, resolved: d.model_health.performance.resolved, pets: d.model_health.performance.pets, history: d.history.length, outcome: [d.model_health.performance.negative, d.model_health.performance.positive, d.model_health.performance.pending], checks: d.active.validation.filter(c => c.status === 'PASSED').length + '/' + d.active.validation.length }))`);
console.log(JSON.stringify({ report, api, problems }, null, 1));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
