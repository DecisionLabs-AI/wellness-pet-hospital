// Task × Run history header check in real Chrome (CDP 9333) against the running app, for every DAG (read-only).
//   node scripts/verify_run_grid_browser.mjs <out_dir> [port]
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
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 950, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300);
await ev(`document.querySelector('button[type="submit"]').click(); true`);
await until(`location.pathname === '/' && typeof openDag === 'function'`); await sleep(1200);
const dags = await ev(`fetch('/api/dags').then(r => r.json()).then(d => d.map(x => x.dag_id))`);
for (const dag of dags) {
  await ev(`openDag('${dag}').then(() => { state.detailHistoryLimit = 25; return openDag('${dag}'); }).then(() => true)`); await sleep(600);
  const r = await ev(`(() => {
    const t = document.querySelector('.history-matrix'); if (!t) return { dag: '${dag}', grid: 'none' };
    const heads = [...t.querySelectorAll('th.run-heading')], btn = heads[0]?.querySelector('button');
    const scroll = document.querySelector('.matrix-scroll');
    const firstCell = t.querySelector('tbody td:first-child'), cellX = () => Math.round(firstCell.getBoundingClientRect().left);
    const before = cellX(); scroll.scrollLeft = scroll.scrollWidth; const after = cellX(); scroll.scrollLeft = 0;
    const statusCells = [...t.querySelectorAll('tbody tr:first-child td')].slice(1);
    const aligned = heads.every((h, i) => Math.abs(h.getBoundingClientRect().left - statusCells[i].getBoundingClientRect().left) < 1);
    return { dag: '${dag}', runs: heads.length, header: heads[0] ? heads[0].innerText.replace(/\\n/g, ' / ') : '—',
      transform: btn ? getComputedStyle(btn).transform : '—', colWidths: [...new Set(heads.map(h => Math.round(h.getBoundingClientRect().width)))],
      headerHeight: Math.round(t.querySelector('thead').getBoundingClientRect().height), aligned,
      tooltip: btn?.title.replace(/\\n/g, ' | '), gridScrolls: scroll.scrollWidth > scroll.clientWidth, stickyTaskColumn: before === after,
      pageHScroll: document.documentElement.scrollWidth > innerWidth };
  })()`);
  console.log(JSON.stringify(r));
}
// Interaction: header selects the run; status cell selects the task (retry button stays available).
await ev(`openDag('wph_raw_to_stg').then(() => true)`); await sleep(500);
const sel = await ev(`(() => { const hs = [...document.querySelectorAll('th.run-heading button')]; hs[hs.length - 2].click();
  const runId = state.activeRun.run_id; const active = document.querySelector('th.run-heading.active button').getAttribute('onclick').includes(runId);
  const cell = document.querySelector('tbody tr:nth-child(3) td:nth-last-child(2) .task-cell'); cell.click();
  return { runSelected: active, task: state.activeTask?.task_id, inspector: !!document.querySelector('.task-inspector h3, .task-inspector .inspector-title'),
    retryButton: [...document.querySelectorAll('.matrix-history-actions button')].map(b => b.textContent).join(' | ') }; })()`);
console.log('interaction', JSON.stringify(sel));
const shot = async (name, clipH) => { const box = await ev(`(() => { const r = document.querySelector('.run-matrix').getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, w: r.width, h: r.height }; })()`);
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: box.x, y: box.y, width: box.w, height: Math.min(box.h, clipH), scale: 1 } });
  fs.writeFileSync(`${out}/grid-${name}.png`, Buffer.from(s.result.data, 'base64')); };
await ev(`openDag('wph_full_pipeline').then(() => true)`); await sleep(600); await shot('full-pipeline', 420);
await ev(`openDag('wph_raw_to_stg').then(() => true)`); await sleep(600); await shot('raw-to-stg', 760);
await ev(`(() => { const s = document.querySelector('.matrix-scroll'); s.scrollLeft = 260; return true; })()`); await sleep(200); await shot('raw-to-stg-scrolled', 420);
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
