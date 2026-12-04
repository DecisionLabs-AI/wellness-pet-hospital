// Favicon check in real Chrome (CDP 9333) against the running app: every page declares the right paw icons,
// they load and decode, and Chrome picks the paw as the tab icon (not the default globe). Run against a headed Chrome.
//   node scripts/verify_favicon_browser.mjs <out_dir> [port]
import fs from 'node:fs';
const [out, port = '8013'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
const icons = (page) => ev(`(async () => Promise.all([...document.querySelectorAll('link[rel~="icon"], link[rel="apple-touch-icon"]')].map(l => new Promise(res => {
  const img = new Image(); img.onload = () => res({ rel: l.rel, href: l.getAttribute('href'), w: img.naturalWidth, h: img.naturalHeight }); img.onerror = () => res({ rel: l.rel, href: l.getAttribute('href'), error: true }); img.src = l.href; }))))()`)
  .then(list => ({ page, list }));
const results = [];
const login = async (role) => {
  await send('Network.clearBrowserCookies');
  await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
  await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(400);
  await ev(`document.querySelector('form').requestSubmit(); true`); await until(`location.pathname !== '/login' && document.readyState === 'complete'`); await sleep(1500);
};
await send('Page.navigate', { url: base + '/login' }); await until(`document.readyState === 'complete'`); await sleep(800);
results.push(await icons('/login'));
for (const [role, page] of [['platform', '/'], ['business', '/management'], ['crm', '/crm']]) { await login(role); results.push(await icons(page)); }
for (const r of results) console.log(r.page.padEnd(12), r.list.map(i => `${i.href.replace('/static/', '').replace('?v=paw1', '')} ${i.error ? 'ERROR' : i.w + 'x' + i.h}`).join(' | '));
// The icon Chrome itself chose for the tab (DevTools target list `faviconUrl`); needs a headed Chrome
// (headless has no tab strip and reports nothing). Missing = Chrome would show the default globe.
const tabIcon = async () => (await (await fetch('http://127.0.0.1:9333/json/list')).json()).find(x => x.id === target.id)?.faviconUrl ?? null;
const expected = { '/login': 'favicon-ops.svg', '/': 'favicon-ops.svg', '/management': 'favicon-portal.svg', '/crm': 'favicon-portal.svg' };
const tab = {};
await send('Page.navigate', { url: base + '/login' }); await sleep(2500); tab['/login'] = await tabIcon();
for (const [role, page] of [['platform', '/'], ['business', '/management'], ['crm', '/crm']]) { await login(role); await sleep(1000); tab[page] = await tabIcon(); }
for (const [page, icon] of Object.entries(tab)) console.log('tab icon', page.padEnd(12), icon ?? 'NONE (default globe)', icon?.includes(expected[page]) ? 'OK' : 'FAIL');
const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(`${out}/favicon-last-page.png`, Buffer.from(s.result.data, 'base64'));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
