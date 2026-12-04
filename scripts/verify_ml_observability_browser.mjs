// Real Chrome against the user's running app (port 8013). Mode "stale" serves the pre-change styles.css
// to reproduce a cached stylesheet; mode "current" uses what the server actually serves.
import fs from 'node:fs';
const [out, mode, staleCss] = process.argv.slice(2), base = 'http://127.0.0.1:8013';
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400 && !m.params.response.url.endsWith('favicon.ico')) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url);
  if (m.method === 'Fetch.requestPaused') send('Fetch.fulfillRequest', { requestId: m.params.requestId, responseCode: 200,
      responseHeaders: [{ name: 'Content-Type', value: 'text/css' }], body: Buffer.from(fs.readFileSync(staleCss)).toString('base64') }); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 25000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr + ' | at ' + JSON.stringify(await ev(`({path: location.pathname, sp: typeof showPage, title: document.title, body: document.body.innerText.slice(0,200)})`))); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
if (mode === 'stale') await send('Fetch.enable', { patterns: [{ urlPattern: '*styles.css*' }] });
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 950, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(400);
await ev(`document.querySelector('form').requestSubmit(); true`);
await until(`location.pathname === '/' && typeof showPage === 'function' && !!document.querySelector('[data-page="observability"]')`); await sleep(2000);
await ev(`document.querySelector('[data-page="observability"]').click(); true`);
await until(`!!document.querySelector('#observabilityContent .ml-kpis')`); await sleep(800);
const report = await ev(`(() => {
  const q = s => document.querySelector(s), box = e => { const r = e.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }; };
  const cs = (s, ...p) => { const e = q(s); if (!e) return 'MISSING'; const c = getComputedStyle(e); return Object.fromEntries(p.map(k => [k, c[k]])); };
  const sheets = [...document.styleSheets].map(s => s.href || 'inline');
  let mlRules = 0; for (const sh of document.styleSheets) { try { const walk = rules => [...rules].forEach(r => { if (/\\.ml-/.test(r.selectorText || '')) mlRules++; if (r.cssRules) walk(r.cssRules); }); walk(sh.cssRules); } catch (e) {} }
  const sheet = { href: sheets.join(' , ') };
  const content = q('#observabilityContent'), charts = [...document.querySelectorAll('.ml-charts > .ml-card')];
  const overflow = [...content.querySelectorAll('.ml-card, .ml-kpi')].filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className);
  return { stylesheet: sheet?.href, mlRules,
    kpis: [...document.querySelectorAll('.ml-kpi')].map(box), kpiRow: cs('.ml-kpis', 'display', 'gridTemplateColumns'),
    evalRow: cs('.ml-eval', 'display', 'gridTemplateColumns'), evalCards: [...document.querySelectorAll('.ml-metric')].map(box), meterFill: cs('.ml-meter i', 'backgroundColor', 'height'),
    chartsRow: cs('.ml-charts', 'display', 'gridTemplateColumns'), chartCards: charts.map(box),
    p1Bar: cs('.ml-bar-track i', 'backgroundColor', 'height', 'width'),
    svg: box(q('.ml-card svg')), svgViewBox: q('.ml-card svg').getAttribute('viewBox'), barFill: cs('.ml-col-bar', 'fill'), zoneFill: cs('.ml-zone', 'fill'),
    ratioMeter: cs('.ml-ratio .ml-meter i', 'backgroundColor', 'width'),
    pills: cs('.ml-pills', 'display', 'listStyleType', 'gridTemplateColumns'), pillBoxes: [...document.querySelectorAll('.ml-pill')].map(box).slice(0, 4),
    tech: q('.ml-tech').open, contentWidth: box(content).w, docScrollWidth: document.documentElement.scrollWidth, overflow };
})()`);
console.log(JSON.stringify(report, null, 1));
const r = await send('Page.captureScreenshot', { format: 'png' });
const full = await ev('document.documentElement.scrollHeight');
const f = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: 0, width: 1500, height: full, scale: 1 } });
fs.writeFileSync(`${out}/live-${mode}-full.png`, Buffer.from(f.result.data, 'base64')); fs.writeFileSync(`${out}/live-${mode}.png`, Buffer.from(r.result.data, 'base64'));
console.log('saved', `${out}/live-${mode}.png`, '| problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
