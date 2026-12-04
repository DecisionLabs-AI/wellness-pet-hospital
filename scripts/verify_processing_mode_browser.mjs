// Processing Mode check through the real web UI (Chrome CDP 9333) on an ISOLATED app instance
// (scripts/e2e_resume_setup.py stack: local folders + local PostgreSQL; never Drive/Supabase).
//   node scripts/verify_processing_mode_browser.mjs <out_dir> <port> <load_date>
import fs from 'node:fs';
const [out, port, day] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 120000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(400); } throw new Error('timeout ' + expr); };
const shot = async (name, h = 1000) => { const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1500, height: h, scale: 1 } }); fs.writeFileSync(`${out}/mode-${name}.png`, Buffer.from(s.result.data, 'base64')); };
const login = async (role) => { await send('Network.clearBrowserCookies'); await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
  await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(300); await ev(`document.querySelector('button[type="submit"]').click(); true`);
  await until(`location.pathname !== '/login' && document.readyState === 'complete'`); await sleep(1200); };
const runDag = async (dag) => {
  await ev(`openDag('${dag}').then(() => true)`); await sleep(400);
  const previous = await ev('state.activeRun?.run_id || null');
  const chip = await ev(`document.querySelector('.run-controls .mode-chip')?.textContent`);
  await ev(`(() => { document.querySelector('#detailDate').value = '${day}'; document.querySelector('.run-controls .primary').click(); return true; })()`);
  await until(`state.activeRun && state.activeRun.dag_id === '${dag}' && state.activeRun.run_id !== ${JSON.stringify(previous)}`);
  const runId = await ev('state.activeRun.run_id');
  await until(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => !['QUEUED','RUNNING'].includes(r.status))`);
  const run = await ev(`fetch('/api/runs/${runId}').then(r => r.json())`);
  return { run, chip };
};
const rawSummary = async (runId) => ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => {
  const c = {}; r.tasks.forEach(t => c[t.status] = (c[t.status] || 0) + 1);
  const ignored = r.tasks.filter(t => (t.events || []).some(e => e.phase === 'CHECKSUM' && e.metadata?.checksum_match_ignored)).length;
  return { run_id: r.run_id, status: r.status, mode: r.metadata.processing_mode, statuses: c, checksum_match_ignored: ignored }; })`);
const setMode = async (mode) => { await ev(`showPage('settings'); true`); await until(`!!document.querySelector('.mode-option') && !settingsState.loading`);
  await ev(`[...document.querySelectorAll('.mode-option')].find(b => b.getAttribute('onclick').includes('${mode}')).click(); true`); await sleep(200);
  await ev(`document.querySelector('.settings-actions .primary').click(); true`); await until(`settingsState.data.processing_mode === '${mode}'`); };

await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
await login('platform');
await ev(`showPage('settings'); true`); await until(`!!document.querySelector('.mode-option')`); await sleep(300);
console.log('settings default:', await ev(`document.querySelector('.settings-meta').textContent`));
await shot('1-settings-default', 820);

// Incremental: first load writes, second run skips.
const r1 = await runDag('wph_raw_to_stg'); console.log('INCREMENTAL run 1', r1.chip, JSON.stringify(await rawSummary(r1.run.run_id)));
const r2 = await runDag('wph_raw_to_stg'); console.log('INCREMENTAL run 2', r2.chip, JSON.stringify(await rawSummary(r2.run.run_id)));

// Switch to Force Reprocess in the UI.
await setMode('FORCE_REPROCESS'); await sleep(300);
console.log('settings after save:', await ev(`document.querySelector('.settings-meta').textContent`));
await shot('2-settings-force', 820);
const r3 = await runDag('wph_raw_to_stg'); console.log('FORCE run 3', r3.chip, JSON.stringify(await rawSummary(r3.run.run_id)));
await ev(`openDag('wph_raw_to_stg', '${r3.run.run_id}', 'visits').then(() => { state.inspectorTab = 'logs'; renderRunExplorer(); return true; })`); await sleep(500);
await shot('3-raw-force-run', 1000);

// Full pipeline under Force: child RAW → STG inherits the mode; PostgreSQL + CRM Daily Ops run normally.
const f1 = await runDag('wph_full_pipeline');
const child1 = f1.run.tasks.find(t => t.task_id === 'wph_raw_to_stg').target_path;
console.log('FORCE full pipeline', f1.chip, f1.run.status, 'mode', f1.run.metadata.processing_mode, '| steps', f1.run.tasks.map(t => t.task_id + ':' + t.status).join(' '), '| child', JSON.stringify(await rawSummary(child1)));
await shot('4-full-force', 760);

// Back to Incremental: the full pipeline child skips unchanged files again.
await setMode('INCREMENTAL');
const f2 = await runDag('wph_full_pipeline');
const child2 = f2.run.tasks.find(t => t.task_id === 'wph_raw_to_stg').target_path;
console.log('INCREMENTAL full pipeline', f2.chip, f2.run.status, 'mode', f2.run.metadata.processing_mode, '| steps', f2.run.tasks.map(t => t.task_id + ':' + t.status).join(' '), '| child', JSON.stringify(await rawSummary(child2)));

await ev(`showPage('runs'); true`); await until(`document.querySelectorAll('#runRows tr').length > 3`); await sleep(500);
console.log('run history modes:', JSON.stringify(await ev(`[...document.querySelectorAll('#runRows tr')].slice(0, 9).map(tr => tr.cells[1].textContent + ' | ' + tr.cells[2].textContent + ' | ' + tr.cells[4].textContent)`)));
await shot('5-run-history', 700);

// RBAC: other roles cannot change the setting.
for (const role of ['business', 'crm']) { await login(role);
  console.log(`RBAC ${role}:`, await ev(`fetch('/api/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ processing_mode: 'FORCE_REPROCESS' }) }).then(async r => r.status + ' ' + (await r.json()).detail)`)); }
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
