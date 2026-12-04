// "Data as of" check in real Chrome (CDP 9333): the header indicator must equal the API coverage metadata and the
// shown data must not extend past it.  node scripts/verify_data_as_of_browser.mjs <out_dir> <business|crm> [port]
import fs from 'node:fs';
const [out, role, port = '8013'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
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
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(400);
await ev(`document.querySelector('form').requestSubmit(); true`);
await until(`!!document.querySelector('#dashboard .box')`); await sleep(1200);
const report = await ev(`(async () => {
  const shown = document.querySelector('#scope').textContent;
  const all = [...document.querySelectorAll('body *')].filter(e => e.children.length === 0 && /Data as of/i.test(e.textContent)).length;
  const iso = d => d ? new Date(d + 'T00:00:00Z').toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' }) : '—';
  if (location.pathname === '/management') {
    const d = await (await fetch('/api/management')).json();
    return { page: location.pathname, shown, indicators: all, api_data_as_of: d.data_as_of, expected: 'Data as of: ' + iso(d.data_as_of),
      latest_visit_in_data: d.totals.through, latest_month_in_trend: d.trend.at(-1)?.bucket, data_within_coverage: d.totals.through <= d.data_as_of,
      score_cutoff_not_used: d.crm_scoring?.score_as_of_date };
  }
  const d = await (await fetch('/api/crm')).json();
  const returned = d.pets.map(p => p.returned_on).filter(Boolean).sort();
  return { page: location.pathname, shown, indicators: all, api_queue_as_of_date: d.queue_as_of_date, expected: 'Data as of: ' + iso(d.queue_as_of_date),
    score_cutoff_not_used: d.score_as_of_date, latest_return_in_queue: returned.at(-1), returns_within_coverage: !returned.length || (returned.at(-1) <= d.queue_as_of_date && returned[0] > d.score_as_of_date),
    pets: d.pets.length, actionable: d.pets.filter(p => p.is_actionable).length, reviews: Object.keys(d.reviews).length };
})()`);
report.match = report.shown === report.expected;
console.log(JSON.stringify(report));
const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1440, height: 420, scale: 1 } });
fs.writeFileSync(`${out}/data-as-of-${role}.png`, Buffer.from(s.result.data, 'base64')); console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
