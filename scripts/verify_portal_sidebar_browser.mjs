// Portal sidebar check in real Chrome against the running app (port 8013; Chrome CDP on 9333).
//   node scripts/verify_portal_sidebar_browser.mjs <out_dir> <business|crm> [width]
import fs from 'node:fs';
const [out, role, width = '1440'] = process.argv.slice(2), base = 'http://127.0.0.1:8013', W = Number(width);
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
await send('Emulation.setDeviceMetricsOverride', { width: W, height: 900, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(400);
await ev(`document.querySelector('form').requestSubmit(); true`);
await until(`!!document.querySelector('.side-brand') && !!document.querySelector('#dashboard .box')`); await sleep(1200);
const report = await ev(`(() => { const q = s => document.querySelector(s), box = e => { const r = e.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; };
  const cs = (s, ...p) => { const c = getComputedStyle(q(s)); return Object.fromEntries(p.map(k => [k, c[k]])); };
  return { path: location.pathname, sidebar: box(q('.side')), text: q('.side').innerText.replace(/\\s+/g, ' '), active: cs('.side-link.active', 'backgroundColor', 'color'),
    logo: box(q('.side-logo svg')), navIcon: box(q('#nav-icon svg')), role: box(q('.side-role')), signout: box(q('.side-signout')),
    guardrail: [...document.querySelectorAll('#dashboard .help')].filter(e => /combine predicted risk/.test(e.textContent)).length,
    css: [...document.styleSheets].map(s => s.href).filter(h => h && /portal-sidebar/.test(h)), hScroll: document.documentElement.scrollWidth > innerWidth }; })()`);
console.log(JSON.stringify(report));
const s = await send('Page.captureScreenshot', { format: 'png' });
fs.writeFileSync(`${out}/portal-sidebar-${role}-${W}.png`, Buffer.from(s.result.data, 'base64')); console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
