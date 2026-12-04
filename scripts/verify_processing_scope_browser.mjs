// "Apply to DAGs" processing-mode scope through the real web UI (Chrome CDP 9333) on an ISOLATED app instance
// (scripts/e2e_resume_setup.py stack: local folders + local PostgreSQL; never Drive/Supabase).
//   node scripts/verify_processing_scope_browser.mjs <out_dir> <port> <load_date>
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
const until = async (expr, ms = 120000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(300); } throw new Error('timeout ' + expr); };
const shot = async (name, h = 900) => { const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1500, height: h, scale: 1 } }); fs.writeFileSync(`${out}/scope-${name}.png`, Buffer.from(s.result.data, 'base64')); };
const openApp = async () => { await send('Page.navigate', { url: base + '/' }); await until(`typeof showPage === 'function' && typeof settingsState === 'object' && !!settingsState.data`); await sleep(800); };
const settingsPage = async () => { await ev(`showPage('settings'); true`); await until(`!!document.querySelector('.apply-dag') && !settingsState.loading`); await sleep(200); };
const settingsView = () => ev(`({ mode: document.querySelector('.mode-option.selected b').textContent.replace(/\\s*\\(default\\)/, ''),
  checked: [...document.querySelectorAll('.apply-dag')].filter(l => l.querySelector('input').checked).map(l => l.querySelector('b').textContent),
  summary: document.querySelectorAll('.settings-meta')[0].textContent })`);
const configure = async (mode, dags) => { await settingsPage();
  await ev(`[...document.querySelectorAll('.mode-option')].find(b => b.getAttribute('onclick').includes('${mode}')).click(); true`);
  for (const dag of ['wph_full_pipeline', 'wph_raw_to_stg']) {
    const want = dags.includes(dag);
    await ev(`(() => { const l = [...document.querySelectorAll('.apply-dag')].find(l => l.querySelector('b').textContent === '${dag}'); const i = l.querySelector('input'); if (i.checked !== ${want}) i.click(); return true; })()`);
  }
  await ev(`document.querySelector('.settings-actions .primary').click(); true`);
  await until(`settingsState.data.processing_mode === '${mode}' && settingsState.data.apply_to_dags.join() === '${dags.join()}'`); };
const runDag = async (dag) => {
  await ev(`openDag('${dag}').then(() => true)`); await sleep(400);
  const previous = await ev('state.activeRun?.run_id || null');
  const chip = await ev(`document.querySelector('.run-controls .mode-chip')?.textContent`);
  await ev(`(() => { document.querySelector('#detailDate').value = '${day}'; document.querySelector('.run-controls .primary').click(); return true; })()`);
  await until(`state.activeRun && state.activeRun.dag_id === '${dag}' && state.activeRun.run_id !== ${JSON.stringify(previous)}`);
  return { runId: await ev('state.activeRun.run_id'), chip };
};
const waitRun = (runId) => until(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => !['QUEUED','RUNNING'].includes(r.status))`);
const summary = (runId) => ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => { const c = {}; r.tasks.forEach(t => c[t.status] = (c[t.status] || 0) + 1);
  return { status: r.status, mode: r.metadata.processing_mode, tasks: c, ignored: r.tasks.filter(t => (t.events || []).some(e => e.phase === 'CHECKSUM' && e.metadata?.checksum_match_ignored)).length }; })`);
const fullRun = async (label, changeWhileRunning) => {
  const { runId, chip } = await runDag('wph_full_pipeline');
  if (changeWhileRunning) { await ev(changeWhileRunning); console.log('  settings changed while the full pipeline was', await ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => r.status)`)); }
  await waitRun(runId);
  const run = await ev(`fetch('/api/runs/${runId}').then(r => r.json())`);
  const child = run.tasks.find(t => t.task_id === 'wph_raw_to_stg').target_path;
  console.log(label, '| chip', chip, '| parent', run.status, run.metadata.processing_mode, '| steps', run.tasks.map(t => t.task_id.replace('wph_', '') + ':' + t.status).join(' '), '| child', JSON.stringify(await summary(child)));
};
const rawRun = async (label) => { const { runId, chip } = await runDag('wph_raw_to_stg'); await waitRun(runId); console.log(label, '| chip', chip, '|', JSON.stringify(await summary(runId))); };

await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300); await ev(`document.querySelector('button[type="submit"]').click(); true`);
await until(`location.pathname === '/'`); await openApp();
await settingsPage(); console.log('default settings', JSON.stringify(await settingsView()));

// A) Force → wph_full_pipeline only. Persisted after a full page reload.
await configure('FORCE_REPROCESS', ['wph_full_pipeline']);
await openApp(); await settingsPage();
console.log('A) after reload', JSON.stringify(await settingsView()), '| server', JSON.stringify(await ev(`fetch('/api/settings').then(r => r.json()).then(s => ({ mode: s.processing_mode, apply_to_dags: s.apply_to_dags, effective: s.effective }))`)));
await shot('1-force-full-only', 900);
await rawRun('A) standalone raw_to_stg #1 (first load)');
await rawRun('A) standalone raw_to_stg #2');
await fullRun('A) full_pipeline');

// B) Settings changed while a full pipeline is running must not affect it (child keeps the parent's captured mode).
await fullRun('B) full_pipeline (settings → Incremental mid-run)', `fetch('/api/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ processing_mode: 'INCREMENTAL', apply_to_dags: ['wph_full_pipeline', 'wph_raw_to_stg'] }) }).then(r => r.status)`);

// C) Force → wph_raw_to_stg only.
await openApp(); await configure('FORCE_REPROCESS', ['wph_raw_to_stg']);
await rawRun('C) standalone raw_to_stg');
await fullRun('C) full_pipeline');
await ev(`openDag('wph_raw_to_stg').then(() => true)`); await sleep(500); await shot('2-raw-chip-force', 520);
await ev(`openDag('wph_full_pipeline').then(() => true)`); await sleep(500); await shot('3-full-chip-incremental', 520);
await openApp(); await settingsPage(); console.log('C) after reload', JSON.stringify(await settingsView())); await shot('4-force-raw-only', 900);
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
