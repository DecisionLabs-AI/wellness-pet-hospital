// Login page check in real Chrome (CDP 9333): layout fits the viewport, role cards select with radios, password
// toggle, invalid-login error, and a real sign-in for each demo role landing on its own page.
//   node scripts/verify_login_browser.mjs <out_dir> [port]
import fs from 'node:fs';
const [out, port = '8013'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400 && !/\/login$/.test(m.params.response.url)) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
const shot = async (name) => { const s = await send('Page.captureScreenshot', { format: 'png' }); fs.writeFileSync(`${out}/${name}.png`, Buffer.from(s.result.data, 'base64')); };
const view = (w, h) => send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: w < 600 });
const open = async () => { await send('Network.clearBrowserCookies'); await send('Page.navigate', { url: base + '/login' }); await until(`document.readyState === 'complete' && !!document.querySelector('.login')`); await sleep(1500); };
const click = (sel) => ev(`(() => { const e = document.querySelector('${sel}'); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`)
  .then(async ([x, y]) => { for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }); });
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
const results = {};
for (const [w, h] of [[1440, 900], [1280, 720], [390, 844]]) {
  await view(w, h); await open(); await click('[data-demo-user="platform"]'); await sleep(200);
  results[`layout ${w}x${h}`] = await ev(`(() => { const c = document.querySelector('.login').getBoundingClientRect();
    return { card: [Math.round(c.x), Math.round(c.y), Math.round(c.width), Math.round(c.height)], verticalScroll: document.documentElement.scrollHeight > innerHeight,
      horizontalScroll: document.documentElement.scrollWidth > innerWidth, submitWidthMatchesForm: Math.abs(document.querySelector('.login-submit').offsetWidth - document.querySelector('.login form').offsetWidth) < 1 }; })()`);
  await shot(`login-${w}x${h}`);
}
await view(1440, 900); await open();
await click('[data-demo-user="business"]'); await sleep(200);
results.selection = await ev(`(() => { const sel = [...document.querySelectorAll('.role-card')].map(c => c.dataset.demoUser + ':' + c.getAttribute('aria-pressed'));
  const c = getComputedStyle(document.querySelector('.role-card[aria-pressed="true"]'));
  return { sel, username: document.querySelector('input[name=username]').value, passwordFilled: document.querySelector('input[name=password]').value.length > 0,
    border: c.borderColor, background: c.backgroundColor, cards: [...document.querySelectorAll('.role-text small')].map(s => s.textContent) }; })()`);
await click('.login-reveal'); await sleep(100);
results.toggleShow = await ev(`[document.querySelector('input[name=password]').type, document.querySelector('.login-reveal').getAttribute('aria-label')]`);
await click('.login-reveal'); await sleep(100);
results.toggleHide = await ev(`[document.querySelector('input[name=password]').type, document.querySelector('.login-reveal').getAttribute('aria-label')]`);
await ev(`document.querySelector('input[name=password]').value = 'wrong-password'; true`);
await click('.login-submit'); await until(`document.readyState === 'complete' && !!document.querySelector('.login-alert')`); await sleep(1200);
results.invalidLogin = await ev(`({ path: location.pathname, alert: document.querySelector('.login-alert').textContent, visible: getComputedStyle(document.querySelector('.login-alert')).display !== 'none' })`);
await shot('login-error');
for (const [role, expected] of [['platform', '/'], ['business', '/management'], ['crm', '/crm']]) {
  await open(); await click(`[data-demo-user="${role}"]`); await sleep(300); await click('.login-submit');
  await until(`location.pathname !== '/login' && document.readyState === 'complete'`); await sleep(1500);
  const path = await ev('location.pathname');
  const denied = await ev(`fetch('${{ platform: '/api/management', business: '/api/crm', crm: '/api/dags' }[role]}').then(r => r.status)`);
  results[`login ${role}`] = { landed: path, expected, ok: path === expected, otherRoleApi: denied };
}
for (const [k, v] of Object.entries(results)) console.log(k.padEnd(22), JSON.stringify(v));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
