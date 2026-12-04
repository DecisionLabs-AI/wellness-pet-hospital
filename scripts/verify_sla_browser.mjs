// SLA panel check in real Chrome against the running app (port 8013): node scripts/verify_sla_browser.mjs <out.png> [load_date]
import fs from 'node:fs';
const [out, loadDate] = process.argv.slice(2), base = 'http://127.0.0.1:8013';
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400 && !m.params.response.url.endsWith('favicon.ico')) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 950, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(400);
await ev(`document.querySelector('form').requestSubmit(); true`);
await until(`location.pathname === '/' && typeof showPage === 'function' && !!document.querySelector('[data-page="monitoring"]')`); await sleep(1500);
await ev(`document.querySelector('[data-page="monitoring"]').click(); true`);
await until(`!!document.querySelector('#slaPanel .sla-summary')`);
if (loadDate) { await ev(`loadSla('${loadDate}'); true`); await sleep(500); await until(`document.querySelector('#slaLoadDate')?.value === '${loadDate}' && !document.querySelector('#slaPanel.sla-loading')`); }
await sleep(600);
const report = await ev(`(() => { const p = document.querySelector('#slaPanel'); const r = p.getBoundingClientRect();
  return { timeline: !!p.querySelector('.sla-timeline'), cards: [...p.querySelectorAll('.sla-card')].map(c => c.innerText.replace(/\\s+/g,' ')),
    rows: [...p.querySelectorAll('.sla-summary tbody tr')].map(t => [...t.cells].map(c => c.innerText.replace(/\\s+/g,' '))),
    sources: p.querySelector('.sla-sources summary')?.innerText, sheet: [...document.styleSheets].map(s=>s.href).filter(h=>h&&h.includes('sla')),
    overflow: document.documentElement.scrollWidth > innerWidth, top: Math.round(r.top + scrollY), h: Math.round(r.height) }; })()`);
console.log(JSON.stringify(report, null, 1));
await ev(`window.scrollTo(0, ${report.top} - 20); true`); await sleep(300);
const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 220, y: report.top - 10, width: 1280, height: report.h + 20, scale: 1 } });
fs.writeFileSync(out, Buffer.from(s.result.data, 'base64')); console.log('saved', out, '| problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
