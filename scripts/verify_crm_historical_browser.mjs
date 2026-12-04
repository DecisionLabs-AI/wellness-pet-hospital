// CRM historical reprocessing through the real web UI (Chrome CDP 9333) on an ISOLATED app
// (scripts/e2e_resume_setup.py stack: local folders + local PostgreSQL). Execution vs publication status.
//   node scripts/verify_crm_historical_browser.mjs <out_dir> <port> <crm_dir>
import fs from 'node:fs';
const [out, port, crmDir] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 120000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (await ev(expr)) return; } catch {} await sleep(300); } throw new Error('timeout ' + expr); };
const queue = () => { if (!fs.existsSync(`${crmDir}/queue.json`)) return { as_of: 'none', updated: null }; const q = JSON.parse(fs.readFileSync(`${crmDir}/queue.json`, 'utf8')); return { as_of: q.queue_as_of_date, updated: q.queue_updated_at.slice(11, 23) }; };
const login = async (role) => { await send('Network.clearBrowserCookies'); await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
  await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(300); await ev(`document.querySelector('button[type="submit"]').click(); true`);
  await until(`location.pathname !== '/login' && document.readyState === 'complete'`); await sleep(1000); };
const configure = async (mode) => { await ev(`showPage('settings'); true`); await until(`document.querySelectorAll('.apply-dag').length === 4 && !settingsState.loading`);
  await ev(`[...document.querySelectorAll('.mode-option')].find(b => b.getAttribute('onclick').includes('${mode}')).click(); setAllScope(true); true`); await sleep(200);
  const enabled = await ev(`!document.querySelector('.settings-actions .primary').disabled`);
  if (enabled) { await ev(`document.querySelector('.settings-actions .primary').click(); true`); await until(`settingsState.data.processing_mode === '${mode}'`); } };
const runDag = async (dag, day) => {
  await ev(`openDag('${dag}').then(() => true)`); await sleep(400);
  const previous = await ev('state.activeRun?.run_id || null');
  await ev(`(() => { document.querySelector('#detailDate').value = '${day}'; document.querySelector('.run-controls .primary').click(); return true; })()`);
  await until(`state.activeRun && state.activeRun.dag_id === '${dag}' && state.activeRun.run_id !== ${JSON.stringify(previous)}`);
  const runId = await ev('state.activeRun.run_id');
  await until(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => !['QUEUED','RUNNING'].includes(r.status))`);
  await ev(`openDag('${dag}', '${runId}').then(() => true)`); await sleep(500);
  return runId;
};
const step = async (label, dag, day, shotName) => {
  const before = queue(); const runId = await runDag(dag, day);
  const r = await ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => ({ status: r.status, mode: r.metadata.processing_mode, pub: r.metadata.crm_publication?.publication,
    crmStep: (r.tasks.find(t => t.task_id === 'wph_crm_daily_ops') || r.tasks.find(t => t.task_id === 'refresh_actionable_queue') || r.tasks[0]).message }))`);
  const panel = await ev(`document.querySelector('.crm-publication')?.innerText.replace(/\\s*\\n\\s*/g, ' | ') || '(none)'`);
  const after = queue();
  console.log(`${label.padEnd(40)} run ${r.status.padEnd(7)} ${String(r.mode).padEnd(15)} | queue ${before.as_of}→${after.as_of} ${before.updated === after.updated ? 'untouched' : 'rewritten'} | ${r.pub}`);
  console.log(`${''.padEnd(40)} panel: ${panel}`);
  if (shotName) { const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 160, width: 1500, height: 520, scale: 1 } }); fs.writeFileSync(`${out}/crmpub-${shotName}.png`, Buffer.from(s.result.data, 'base64')); }
  return after;
};
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
await login('crm');
await ev(`fetch('/api/crm').then(r => r.json()).then(d => fetch('/api/crm/reviews/PET_00001', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'Investigating', note: 'keep this review', run_id: d.run_id }) })).then(r => r.status)`).catch(() => null);
await login('platform');
await until(`typeof settingsState === 'object' && !!settingsState.data`);
console.log('--- INCREMENTAL ---'); await configure('INCREMENTAL');
await step('full_pipeline 2026-11-08 (first)', 'wph_full_pipeline', '2026-11-08');
await step('full_pipeline 2026-11-09 (newer)', 'wph_full_pipeline', '2026-11-09');
await step('crm_daily_ops 2026-11-08 (historical)', 'wph_crm_daily_ops', '2026-11-08', 'historical-crm');
await step('full_pipeline 2026-11-08 (historical)', 'wph_full_pipeline', '2026-11-08', 'historical-full');
await step('crm_daily_ops 2026-11-09 (same date)', 'wph_crm_daily_ops', '2026-11-09');
console.log('--- FORCE REPROCESS (all four DAGs) ---'); await configure('FORCE_REPROCESS');
await step('crm_daily_ops 2026-11-08 (historical)', 'wph_crm_daily_ops', '2026-11-08');
await step('full_pipeline 2026-11-08 (historical)', 'wph_full_pipeline', '2026-11-08');
await step('crm_daily_ops 2026-11-09 (same date)', 'wph_crm_daily_ops', '2026-11-09', 'same-date-force');
await step('full_pipeline 2026-11-10 (newer)', 'wph_full_pipeline', '2026-11-10');
await step('crm_daily_ops 2026-11-09 (historical again)', 'wph_crm_daily_ops', '2026-11-09');
await ev(`showPage('runs'); true`); await until(`document.querySelectorAll('#runRows tr').length > 5`); await sleep(400);
const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 160, width: 1500, height: 640, scale: 1 } }); fs.writeFileSync(`${out}/crmpub-run-history.png`, Buffer.from(s.result.data, 'base64'));
console.log('history files:', fs.readdirSync(`${crmDir}/queue_history`).map(d => d + ': ' + fs.readdirSync(`${crmDir}/queue_history/${d}`).join(', ')).join(' ; '));
await login('crm');
console.log('CRM dashboard:', JSON.stringify(await ev(`fetch('/api/crm').then(r => r.json()).then(d => ({ queue_as_of: d.queue_as_of_date, review: d.reviews.PET_00001 && d.reviews.PET_00001.note, risk: d.pets[0].predicted_personalized_nonreturn_risk, priority: d.pets[0].priority_group }))`)));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
