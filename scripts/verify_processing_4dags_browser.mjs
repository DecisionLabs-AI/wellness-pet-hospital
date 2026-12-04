// Processing Mode across all four operational DAGs through the real web UI (Chrome CDP 9333) on an ISOLATED app
// (scripts/e2e_resume_setup.py stack: local folders + local PostgreSQL; never Drive/Supabase).
//   node scripts/verify_processing_4dags_browser.mjs <out_dir> <port> <load_date> <restart_script>
// Each DAG runs twice on the same load date per mode; the full pipeline checks child inheritance; the server is
// restarted to prove the setting is persisted on the backend.
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
const [out, port, day, restart] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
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
const shot = async (name, h = 1000) => { const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1500, height: h, scale: 1 } }); fs.writeFileSync(`${out}/4dags-${name}.png`, Buffer.from(s.result.data, 'base64')); };
const DAGS = ['wph_full_pipeline', 'wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops'];
const login = async (role) => { await send('Network.clearBrowserCookies'); await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="${role}"]')`);
  await sleep(1500); await ev(`document.querySelector('[data-demo-user="${role}"]').click(); true`); await sleep(300); await ev(`document.querySelector('button[type="submit"]').click(); true`);
  await until(`location.pathname !== '/login' && document.readyState === 'complete'`); await sleep(1000); };
const openApp = async () => { await send('Page.navigate', { url: base + '/' }); await until(`typeof showPage === 'function' && typeof settingsState === 'object' && !!settingsState.data`); await sleep(600); };
const settingsPage = async () => { await ev(`showPage('settings'); true`); await until(`document.querySelectorAll('.apply-dag').length === 4 && !settingsState.loading`); await sleep(200); };
const view = () => ev(`({ mode: document.querySelector('.mode-option.selected b').textContent.replace(/\\s*\\(default\\)/, ''),
  checked: [...document.querySelectorAll('.apply-dag')].filter(l => l.querySelector('input').checked).map(l => l.querySelector('b').textContent),
  effective: settingsState.data.effective })`);
const configure = async (mode, dags) => { await settingsPage();
  await ev(`[...document.querySelectorAll('.mode-option')].find(b => b.getAttribute('onclick').includes('${mode}')).click(); true`);
  await ev(`setAllScope(false); true`);
  for (const dag of dags) await ev(`[...document.querySelectorAll('.apply-dag')].find(l => l.querySelector('b').textContent === '${dag}').querySelector('input').click(); true`);
  await ev(`document.querySelector('.settings-actions .primary').click(); true`);
  await until(`settingsState.data.processing_mode === '${mode}' && settingsState.data.apply_to_dags.join() === '${dags.join()}'`); };
const runDag = async (dag) => {
  await ev(`openDag('${dag}').then(() => true)`); await sleep(400);
  const previous = await ev('state.activeRun?.run_id || null');
  const chip = await ev(`document.querySelector('.run-controls .mode-chip')?.textContent || '(no chip)'`);
  await ev(`(() => { document.querySelector('#detailDate').value = '${day}'; document.querySelector('.run-controls .primary').click(); return true; })()`);
  await until(`state.activeRun && state.activeRun.dag_id === '${dag}' && state.activeRun.run_id !== ${JSON.stringify(previous)}`);
  const runId = await ev('state.activeRun.run_id');
  await until(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => !['QUEUED','RUNNING'].includes(r.status))`);
  return { runId, chip };
};
const describe = (runId) => ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => {
  const c = {}; r.tasks.forEach(t => c[t.status] = (c[t.status] || 0) + 1);
  const ev = (phase) => r.tasks.flatMap(t => (t.events || []).filter(e => e.phase === phase && e.status === 'SUCCESS'));
  return { status: r.status, mode: r.metadata.processing_mode, tasks: c,
    raw_ignored: ev('CHECKSUM').filter(e => e.metadata?.checksum_match_ignored).length || undefined,
    pg_upserted: r.dag_id === 'wph_stg_to_postgres' ? r.tasks.reduce((n, t) => n + (t.loaded_rows || 0), 0) : undefined,
    pg_commit_mode: ev('COMMIT_POSTGRES_BATCH')[0]?.metadata?.processing_mode,
    crm: r.dag_id === 'wph_crm_daily_ops' ? r.tasks[0].message : undefined }; })`);
const queue = () => ev(`fetch('/api/runs').then(() => true)`);
const log = async (label, dag) => { const { runId, chip } = await runDag(dag); const d = await describe(runId); console.log(label.padEnd(34), chip.padEnd(24), JSON.stringify(d)); return runId; };

await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });

// Staff review made by OPS/CRM before any processing (must survive every run).
await login('crm');
console.log('staff review saved:', await ev(`fetch('/api/crm').then(r => r.json()).then(d => fetch('/api/crm/reviews/PET_00001', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'Investigating', note: 'E2E note — must be preserved', run_id: d.run_id }) })).then(r => r.status)`));
await login('platform'); await openApp(); await settingsPage();
console.log('default settings', JSON.stringify(await view()));

console.log('--- INCREMENTAL (default, all four checked) ---');
for (const dag of ['wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops']) for (const n of [1, 2]) await log(`${dag} #${n}`, dag);
await log('wph_full_pipeline', 'wph_full_pipeline');

console.log('--- FORCE REPROCESS, all four checked ---');
await configure('FORCE_REPROCESS', DAGS);
await settingsPage(); await shot('1-settings-force-all', 1000);
for (const dag of ['wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops']) for (const n of [1, 2]) await log(`${dag} #${n}`, dag);
const full = await log('wph_full_pipeline', 'wph_full_pipeline');
const children = await ev(`fetch('/api/runs/${full}').then(r => r.json()).then(r => r.tasks.map(t => t.target_path))`);
for (const c of children) console.log('   child', JSON.stringify({ run: c.split('__')[0], ...(await describe(c)) }));

console.log('--- FORCE REPROCESS, only wph_full_pipeline checked ---');
await configure('FORCE_REPROCESS', ['wph_full_pipeline']);
await log('wph_stg_to_postgres (standalone)', 'wph_stg_to_postgres');
const full2 = await log('wph_full_pipeline', 'wph_full_pipeline');
for (const c of await ev(`fetch('/api/runs/${full2}').then(r => r.json()).then(r => r.tasks.map(t => t.target_path))`)) console.log('   child', JSON.stringify({ run: c.split('__')[0], ...(await describe(c)) }));

console.log('--- persistence: Force for raw_to_stg + crm_daily_ops, then SERVER RESTART ---');
await configure('FORCE_REPROCESS', ['wph_raw_to_stg', 'wph_crm_daily_ops']);
execFileSync('bash', [restart], { stdio: 'inherit' });
await login('platform'); await openApp(); await settingsPage();
console.log('after restart + reopen', JSON.stringify(await view()));
await shot('2-settings-after-restart', 1000);
for (const dag of DAGS) { await ev(`openDag('${dag}').then(() => true)`); await sleep(300); console.log('  chip', dag.padEnd(22), await ev(`document.querySelector('.run-controls .mode-chip')?.textContent`)); }
await ev(`openDag('wph_stg_to_postgres').then(() => true)`); await sleep(400); await shot('3-postgres-chip', 520);

await login('crm');
console.log('staff review after all runs:', JSON.stringify(await ev(`fetch('/api/crm').then(r => r.json()).then(d => ({ review: d.reviews['PET_00001'] && { status: d.reviews['PET_00001'].status, note: d.reviews['PET_00001'].note }, queue_as_of: d.queue_as_of_date, queue_updated_at: d.queue_updated_at, score_cutoff: d.score_as_of_date, risk: d.pets[0].predicted_personalized_nonreturn_risk }))`)));
console.log('problems', JSON.stringify(problems.filter(p => !p.includes('/api/runs/'))));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
