// End-to-end check of full-pipeline recovery through the real web UI (Chrome CDP 9333), against an ISOLATED app
// instance prepared by scripts/e2e_resume_setup.py (local folders + local disposable PostgreSQL; never Drive/Supabase).
//   node scripts/verify_resume_browser.mjs <out_dir> <port> <load_date> <env_file>
// Flow: Run DAG (full pipeline) → RAW → STG fails (visits.csv missing) → add the file → child "Retry failed"
//       → parent shows recovery + Resume pipeline → resume → PostgreSQL and CRM Daily Ops succeed.
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
const [out, port, loadDate, envFile] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url); });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 120000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(500); } throw new Error('timeout ' + expr); };
const shot = async (name) => { const h = await ev('document.documentElement.scrollHeight');
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: 0, width: 1500, height: Math.min(h, 1700), scale: 1 } });
  fs.writeFileSync(`${out}/resume-${name}.png`, Buffer.from(s.result.data, 'base64')); };
const runStatus = (runId) => ev(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => r.status)`);
const waitRun = async (runId) => { await until(`fetch('/api/runs/${runId}').then(r => r.json()).then(r => !['QUEUED','RUNNING'].includes(r.status))`); return runStatus(runId); };
const log = (...a) => console.log(...a);

await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300);
await ev(`document.querySelector('button[type="submit"]').click(); true`);
await until(`location.pathname === '/' && typeof openDag === 'function' && typeof resumePanelHtml === 'function'`); await sleep(1500);

// 1. Run the full pipeline from its DAG page (Run DAG with the chosen load date).
await ev(`openDag('wph_full_pipeline').then(() => true)`); await sleep(500);
await ev(`(() => { document.querySelector('#detailDate').value = '${loadDate}'; document.querySelector('.run-controls .primary').click(); return true; })()`);
await until(`state.activeRun && state.activeRun.dag_id === 'wph_full_pipeline' && state.activeRun.load_date === '${loadDate}'`);
const failedId = await ev('state.activeRun.run_id');
log('1 full pipeline', failedId, '→', await waitRun(failedId));
await ev(`openDag('wph_full_pipeline', '${failedId}').then(() => true)`);
await until(`!!document.querySelector('.resume-panel') && !document.querySelector('.resume-panel').textContent.includes('Checking child retries')`);
const before = await ev(`({ steps: state.activeRun.tasks.map(t => t.task_id + ':' + t.status), panel: document.querySelector('.resume-panel').innerText.replace(/\\s+/g, ' '),
  resumeDisabled: document.querySelector('.resume-buttons .primary').disabled })`);
log('  parent before recovery', JSON.stringify(before));
await shot('1-failed-not-ready');

// 2. Fix the source and retry the failed child run with the existing "Retry failed" button.
execFileSync('bash', ['-c', `source "${envFile}" && PYTHONPATH=.:tests .venv-platform/bin/python scripts/e2e_resume_setup.py ${loadDate} --add-missing 2>/dev/null`], { stdio: 'inherit' });
const childId = await ev(`state.activeRun.tasks.find(t => t.task_id === 'wph_raw_to_stg').target_path`);
await ev(`openDag('wph_raw_to_stg', '${childId}').then(() => true)`); await sleep(500);
const retryLabel = await ev(`[...document.querySelectorAll('.matrix-history-actions button')].find(b => b.textContent.startsWith('Retry')).textContent`);
await ev(`[...document.querySelectorAll('.matrix-history-actions button')].find(b => b.textContent.startsWith('Retry')).click(); true`);
await until(`state.activeDag.dag_id === 'wph_raw_to_stg' && state.activeRun && state.activeRun.run_id !== '${childId}'`);
const retryId = await ev('state.activeRun.run_id');
log('2 child retry', `"${retryLabel}"`, retryId, '→', await waitRun(retryId));
log('  original parent still', await runStatus(failedId));

// 3. Back on the parent: recovery panel → Resume pipeline.
await ev(`openDag('wph_full_pipeline', '${failedId}').then(() => true)`);
await until(`!!document.querySelector('.resume-panel') && !!document.querySelector('.resume-ready, .resume-reason')`);
const ready = await ev(`({ panel: document.querySelector('.resume-panel').innerText.replace(/\\s+/g, ' '), resumeDisabled: document.querySelector('.resume-buttons .primary').disabled })`);
log('3 parent recovery panel', JSON.stringify(ready));
await shot('2-ready-to-resume');
await ev(`document.querySelector('.resume-buttons .primary').click(); true`);
await until(`state.activeRun && state.activeRun.run_id !== '${failedId}' && state.activeRun.metadata?.resume_of === '${failedId}'`);
const resumedId = await ev('state.activeRun.run_id');
log('  resume run', resumedId, '→', await waitRun(resumedId));
await ev(`openDag('wph_full_pipeline', '${resumedId}').then(() => true)`); await sleep(800);
const after = await ev(`({ steps: state.activeRun.tasks.map(t => t.task_id + ':' + t.status + ':' + (t.message || '').slice(0, 90)), parent: state.activeRun.parent_run_id,
  panel: document.querySelector('.resume-panel')?.innerText.replace(/\\s+/g, ' ') })`);
log('4 resumed run', JSON.stringify(after, null, 1));
await shot('3-resumed-success');
await ev(`openDag('wph_full_pipeline', '${failedId}').then(() => true)`); await sleep(800);
log('5 original run', await runStatus(failedId), '|', await ev(`document.querySelector('.resume-panel')?.innerText.replace(/\\s+/g, ' ')`));
await shot('4-original-preserved');
const again = await ev(`fetch('/api/runs/${failedId}/resume', { method: 'POST', headers: { 'Content-Type': 'application/json' } }).then(async r => r.status + ' ' + (await r.json()).detail)`);
log('6 second resume of the same failed run:', again);
const runs = await ev(`fetch('/api/runs').then(r => r.json()).then(rs => rs.map(r => r.dag_id + ' ' + r.status + ' ' + r.run_id))`);
log('7 all runs\n  ' + runs.join('\n  '));
log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
