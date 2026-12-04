// Data Platform shell check in real Chrome (CDP 9333): Environment badge in the header, role profile above Sign out
// at the sidebar bottom, at desktop and collapsed widths; Sign out still works.
//   node scripts/verify_platform_shell_browser.mjs <out_dir> [port]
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
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
const login = async () => { await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
  await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300);
  await ev(`document.querySelector('button[type="submit"]').click(); true`); await until(`location.pathname === '/' && !!document.querySelector('.side-profile')`); await sleep(1000); };
for (const [w, h] of [[1440, 900], [1000, 800]]) {
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  if (w === 1440) await login(); else { await send('Page.reload'); await until(`!!document.querySelector('.side-profile')`); await sleep(800); }
  const r = await ev(`(() => { const box = s => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), visible: r.width > 0 && getComputedStyle(e).display !== 'none' }; };
    return { width: ${w}, env: box('header .env-badge'), envText: document.querySelector('header .env-badge')?.innerText.replace(/\\s+/g, ' '), title: box('header h1'),
      envInSidebar: !!document.querySelector('.sidebar .environment, .sidebar .env-badge'), profile: box('.side-profile'), profileText: box('.side-profile > div')?.visible ? document.querySelector('.side-profile').innerText.replace(/\\s+/g, ' ') : '(collapsed: avatar only)',
      signout: box('.nav.signout'), sidebarHeight: innerHeight, signoutBelowProfile: document.querySelector('.nav.signout').getBoundingClientRect().top > document.querySelector('.side-profile').getBoundingClientRect().bottom,
      pageHScroll: document.documentElement.scrollWidth > innerWidth }; })()`);
  console.log(JSON.stringify(r));
  const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(`${out}/shell-${w}.png`, Buffer.from(s.result.data, 'base64'));
}
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
await ev(`document.querySelector('.nav.signout').click(); true`); await until(`location.pathname === '/login'`);
console.log('sign out →', await ev('location.pathname'), '| protected page after sign out →', await ev(`fetch('/api/dags').then(r => r.status)`));
console.log('problems', JSON.stringify(problems.filter(p => !p.endsWith('/api/dags'))));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
