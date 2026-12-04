// Kanban drag & drop check in real Chrome (CDP 9333) against the running app. Drag events are dispatched in the page;
// the review PUT is intercepted and answered in the browser, so real staff reviews are not changed.
//   node scripts/verify_kanban_dnd_browser.mjs <out_dir> [port]
import fs from 'node:fs';
const [out, port = '8013'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = []; const puts = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url);
  if (m.method === 'Fetch.requestPaused') { puts.push(JSON.parse(m.params.request.postData || '{}'));
    send('Fetch.fulfillRequest', { requestId: m.params.requestId, responseCode: 200, responseHeaders: [{ name: 'Content-Type', value: 'application/json' }], body: Buffer.from('{"saved":true}').toString('base64') }); } });
const ev = async e => (await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true })).result.result.value;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { if (await ev(expr)) return; await sleep(250); } throw new Error('timeout ' + expr); };
await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });
await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/crm/reviews/*', requestStage: 'Request' }] });
await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: base + '/login' }); await until(`!!document.querySelector('[data-demo-user="crm"]')`);
await sleep(1500); await ev(`document.querySelector('[data-demo-user="crm"]').click(); true`); await sleep(300);
await ev(`document.querySelector('button[type="submit"]').click(); true`);
await until(`location.pathname === '/crm' && !!document.querySelector('#work .board .petcard[draggable="true"]')`); await sleep(800);
const lanes = () => ev(`[...document.querySelectorAll('#work .lane')].map(l => l.querySelector('h3').textContent + ' ' + l.querySelector('.tag').textContent)`);
const before = await lanes();
const pet = await ev(`document.querySelector('#work .lane .petcard[data-pet]').dataset.pet`);
// dragstart → zones visible → screenshot → dragover/drop on "Investigating"
await ev(`(() => { window.__dt = new DataTransfer(); const c = document.querySelector('.petcard[data-pet="${pet}"]');
  c.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: window.__dt })); return true; })()`);
await sleep(200);
const zones = await ev(`[...document.querySelectorAll('.board.dragging .drop-zone')].map(z => z.textContent + (z.classList.contains('current') ? ' (current)' : '') + ' visible=' + (z.offsetHeight > 0))`);
await ev(`(() => { const z = document.querySelector('[data-drop-status="Investigating"]'); z.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: window.__dt })); return true; })()`);
const s1 = await send('Page.captureScreenshot', { format: 'png', clip: { x: 260, y: 330, width: 1180, height: 600, scale: 1 } });
fs.writeFileSync(`${out}/kanban-dragging.png`, Buffer.from(s1.result.data, 'base64'));
await ev(`(() => { const z = document.querySelector('[data-drop-status="Investigating"]'); z.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: window.__dt }));
  document.querySelector('.petcard[data-pet="${pet}"]')?.dispatchEvent(new DragEvent('dragend', { bubbles: true })); return true; })()`);
await sleep(900);
const after = await lanes();
const inProgress = await ev(`[...document.querySelectorAll('#work .lane')][1].innerText.includes('${pet}')`);
// Second move: In progress → Closed / No action
await ev(`(() => { window.__dt = new DataTransfer(); const c = document.querySelector('.petcard[data-pet="${pet}"]');
  c.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: window.__dt }));
  const z = document.querySelector('[data-drop-status="No action"]');
  z.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: window.__dt }));
  z.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: window.__dt })); return true; })()`);
await sleep(900);
const closed = await ev(`[...document.querySelectorAll('#work .lane')][2].innerText.includes('${pet}')`);
const panel = await ev(`document.querySelector('#panel .pet-review-inline select')?.value`);
const feedback = await ev(`document.querySelector('#feedback')?.textContent`);
const s2 = await send('Page.captureScreenshot', { format: 'png', clip: { x: 260, y: 330, width: 1180, height: 600, scale: 1 } });
fs.writeFileSync(`${out}/kanban-after-drop.png`, Buffer.from(s2.result.data, 'base64'));
console.log(JSON.stringify({ pet, before, zones, after, movedToInProgress: inProgress, movedToClosed: closed, panelStatus: panel, feedback, savedRequests: puts }, null, 1));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
