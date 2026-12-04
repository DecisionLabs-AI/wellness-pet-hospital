// Settings change while a full pipeline is RUNNING: its RAW → STG child must keep the parent's captured mode.
// Isolated app on 8015 only (scripts/e2e_resume_setup.py stack). Usage: node scripts/verify_processing_mode_midrun.mjs
const base = 'http://127.0.0.1:8015';
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map();
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
await send('Page.enable'); await send('Page.navigate', { url: base + '/login' }); await sleep(2500);
await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300); await ev(`document.querySelector('button[type="submit"]').click(); true`); await sleep(2500);
const result = await ev(`(async () => {
  const j = { 'Content-Type': 'application/json' };
  await fetch('/api/settings', { method: 'PUT', headers: j, body: JSON.stringify({ processing_mode: 'FORCE_REPROCESS', apply_to_dags: ['wph_full_pipeline'] }) });
  const queued = await (await fetch('/api/dags/wph_full_pipeline/runs', { method: 'POST', headers: j, body: JSON.stringify({ load_date: '2026-11-08' }) })).json();
  const put = await fetch('/api/settings', { method: 'PUT', headers: j, body: JSON.stringify({ processing_mode: 'INCREMENTAL', apply_to_dags: [] }) });
  const settingsAt = (await put.json()).updated_at;
  const parentAtChange = (await (await fetch('/api/runs/' + queued.run_id)).json());
  let run; for (let i = 0; i < 100; i++) { run = await (await fetch('/api/runs/' + queued.run_id)).json(); if (!['QUEUED','RUNNING'].includes(run.status)) break; await new Promise(r => setTimeout(r, 300)); }
  const childId = run.tasks.find(t => t.task_id === 'wph_raw_to_stg').target_path;
  const child = await (await fetch('/api/runs/' + childId)).json();
  const c = {}; child.tasks.forEach(t => c[t.status] = (c[t.status] || 0) + 1);
  return { parent: queued.run_id, parent_status_when_settings_changed: parentAtChange.status, settings_changed_at: settingsAt, child_queued_at: child.started_at,
    child_created_after_change: child.started_at > settingsAt, parent_mode: run.metadata.processing_mode, child_mode: child.metadata.processing_mode, child_tasks: c, final: run.status };
})()`);
console.log(JSON.stringify(result, null, 1));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
