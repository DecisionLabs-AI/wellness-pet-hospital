// Task Details (Load date + recorded Processing mode) and the Recovery "checking" indicator, in real Chrome (CDP 9333).
//   node scripts/verify_task_mode_browser.mjs <out_dir> <port> <failed_full_run> <force_raw_run> <old_raw_run>
// The /resume response is HELD in the browser for 6 s only to capture the in-progress state (server answer unchanged).
import fs from 'node:fs';
const [out, port, failedRun, forceRun, oldRun] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = []; let held = null;
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url);
  if (m.method === 'Fetch.requestPaused') held = m.params.requestId; });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 60000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
const shot = async (name, y, h) => { const s = await send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y, width: 1500, height: h, scale: 1 } }); fs.writeFileSync(`${out}/${name}.png`, Buffer.from(s.result.data, 'base64')); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="platform"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="platform"]').click(); true`); await sleep(300);
await ev(`document.querySelector('button[type="submit"]').click(); true`); await until(`location.pathname === '/' && typeof openDag === 'function'`); await sleep(1000);

// 1) Recovery checking indicator.
await send('Fetch.enable', { patterns: [{ urlPattern: '*/resume', requestStage: 'Request' }] });
await ev(`openDag('wph_full_pipeline', '${failedRun}').then(() => true)`);
await until(`!!document.querySelector('.resume-checking')`); await sleep(2200);
const t1 = await ev(`document.getElementById('resumeElapsed')?.textContent`); await sleep(1100);
const t2 = await ev(`document.getElementById('resumeElapsed')?.textContent`);
const checking = await ev(`({ button: document.querySelector('.resume-buttons .primary').textContent, disabled: document.querySelector('.resume-buttons .primary').disabled,
  spinnerAnimation: getComputedStyle(document.querySelector('.resume-spinner')).animationName, text: document.querySelector('.resume-checking').innerText.replace(/\\s+/g, ' ').slice(0, 160) })`);
console.log('checking state', JSON.stringify({ elapsedTicks: [t1, t2], ...checking }));
const top = await ev(`document.querySelector('.resume-panel').getBoundingClientRect().top + scrollY - 10`);
await shot('resume-checking', top, 200);
await sleep(2500); await send('Fetch.continueRequest', { requestId: held }); await send('Fetch.disable');
await until(`!document.querySelector('.resume-checking')`);
console.log('after response', JSON.stringify(await ev(`({ panel: document.querySelector('.resume-panel').innerText.replace(/\\s+/g, ' ').slice(0, 220) })`)));

// 2) Task Details (DAG inspector) for runs with and without a recorded mode, and the scoring DAG.
const details = async (dag, runId, taskId) => { await ev(`openDag('${dag}', ${runId ? `'${runId}'` : 'null'}${taskId ? `, '${taskId}'` : ''}).then(() => { state.inspectorTab = 'details'; renderRunExplorer(); return true; })`); await sleep(500);
  return ev(`(() => { const dl = document.querySelector('.task-inspector .detail-list'); const terms = [...dl.querySelectorAll('dt')].map(d => d.textContent);
    const val = t => { const i = terms.indexOf(t); return i < 0 ? null : dl.querySelectorAll('dd')[i].textContent; };
    return { dag: '${dag}', run: state.activeRun.run_id, picker: document.querySelector('#detailDate').value, order: terms.slice(0, 5).join(' › '),
      loadDate: val('Load date'), runLoadDate: state.activeRun.load_date, mode: val('Processing mode'), recorded: state.activeRun.metadata.processing_mode || null }; })()`); };
// Change the date picker and the current Settings first, to prove neither is used.
await ev(`openDag('wph_raw_to_stg').then(() => { document.querySelector('#detailDate').value = '2030-01-01'; return true; })`);
const settingsNow = await ev(`fetch('/api/settings').then(r => r.json()).then(s => JSON.stringify(s.effective))`);
console.log('current settings (not used):', settingsNow);
for (const [dag, run, task] of [['wph_raw_to_stg', forceRun, 'visits'], ['wph_raw_to_stg', oldRun, 'visits'], ['wph_stg_to_postgres', null, null], ['wph_crm_daily_ops', null, null], ['wph_full_pipeline', null, null], ['wph_pet_model_score', null, null]])
  console.log('inspector', JSON.stringify(await details(dag, run, task)));
await details('wph_raw_to_stg', forceRun, 'visits');
const top2 = await ev(`document.querySelector('.task-inspector').getBoundingClientRect().top + scrollY`);
await shot('task-details-mode', top2, 520);

// 3) Monitoring task dialog (same fields).
await ev(`showPage('monitoring'); true`); await sleep(800);
const monitor = await ev(`(async () => { const run = await api('/api/runs/${forceRun}'); const task = run.tasks.find(t => t.task_id === 'visits');
  $('monitorTaskDialog').showModal(); state.monitorTaskDetail = { run, task }; state.monitorTaskDetailTab = 'details'; renderMonitorTaskDetail();
  const dl = document.querySelector('#monitorTaskDialogBody .detail-list'); const t = [...dl.querySelectorAll('dt')].map(d => d.textContent);
  return { order: t.join(' › '), mode: dl.querySelectorAll('dd')[t.indexOf('Processing mode')].textContent, loadDate: dl.querySelectorAll('dd')[t.indexOf('Load date')].textContent }; })()`);
console.log('monitoring dialog', JSON.stringify(monitor));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
