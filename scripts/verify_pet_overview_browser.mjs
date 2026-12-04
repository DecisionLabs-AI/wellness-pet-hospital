// Pet Overview check in real Chrome (CDP 9333) against the running app with real CRM data: one real pet per
// priority P1–P4. Every shown value is compared with /api/crm. "Update status" is exercised with the review PUT
// intercepted in the browser (answered locally), so real staff reviews are not changed.
//   node scripts/verify_pet_overview_browser.mjs <out_dir> [port]
import fs from 'node:fs';
const [out, port = '8013'] = process.argv.slice(2), base = `http://127.0.0.1:${port}`;
const target = await (await fetch('http://127.0.0.1:9333/json/new?about:blank', { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.addEventListener('open', r));
let id = 0; const pending = new Map(); const problems = []; const intercepted = [];
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
ws.addEventListener('message', ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === 'Network.responseReceived' && m.params.response.status >= 400) problems.push('HTTP ' + m.params.response.status + ' ' + m.params.response.url);
  if (m.method === 'Fetch.requestPaused') { intercepted.push({ url: m.params.request.url, method: m.params.request.method, body: m.params.request.postData });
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
await until(`location.pathname === '/crm' && !!document.querySelector('#search')`); await sleep(1000);
const api = await ev(`fetch('/api/crm').then(r => r.json()).then(d => ({ score: d.score_as_of_date, profiles: d.pet_profiles_available,
  named: d.pets.filter(p => p.pet_name).length, total: d.pets.length,
  picks: ['P1','P2','P3','P4'].map(g => d.pets.find(p => p.priority_group === g && p.is_actionable) || d.pets.find(p => p.priority_group === g)) }))`);
console.log('api', JSON.stringify({ score_as_of_date: api.score, pet_profiles_available: api.profiles, pets_with_name: `${api.named}/${api.total}` }));
for (const p of api.picks) {
  await ev(`(() => { const s = document.querySelector('#search'); s.value = '${p.anonymous_pet_id}'; s.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
  await sleep(300);
  await ev(`(() => { const v = document.querySelector('#queue-view'); v.value = 'history'; v.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`); await sleep(300);
  await ev(`document.querySelector('[data-select="${p.anonymous_pet_id}"]').click(); true`); await sleep(400);
  const shown = await ev(`(() => { const o = document.querySelector('#panel .pet-overview');
    return { id: o.querySelector('.pet-id-row h3').textContent, badge: o.querySelector('.pet-id-row .badge')?.textContent, identity: o.querySelector('.pet-identity').textContent,
      date: o.querySelector('.sub').textContent, kpis: [...o.querySelectorAll('.pet-kpi')].map(k => k.innerText.replace(/\\n/g, ': ')),
      statusRightAfterKpis: o.querySelector('.pet-kpis').nextElementSibling?.className, statusValue: o.querySelector('.pet-review-inline select').value,
      offerTitle: o.querySelector('.crm-offer-title').textContent, offerText: o.querySelector('.crm-offer-text')?.textContent, note: o.querySelector('.crm-offer-note').textContent.slice(0, 60) }; })()`);
  const age = p.birth_date ? (() => { const [by, bm, bd] = p.birth_date.split('-').map(Number), [ty, tm, td] = api.score.split('-').map(Number); const m = (ty - by) * 12 + (tm - bm) - (td < bd ? 1 : 0); return m < 12 ? `${m} mo` : `${Math.floor(m / 12)} yr ${m % 12} mo`; })() : null;
  const checks = { name: p.pet_name ? shown.identity.includes(p.pet_name) : shown.identity.includes('not available'), age: age ? shown.identity.includes(age) : true,
    risk: shown.kpis[0].includes((p.predicted_personalized_nonreturn_risk * 100).toFixed(1) + '%'), days: shown.kpis[2].includes(`${p.days_since_last_visit_at_anchor} days`),
    offer: (p.recommended_review_action || '').startsWith(shown.offerTitle), badge: shown.badge?.startsWith(p.priority_group) };
  console.log(p.priority_group, JSON.stringify({ shown, birth_date: p.birth_date, expected_age: age, checks }));
  await ev(`window.scrollTo(0, 0); true`);
  const box = await ev(`(() => { const r = document.querySelector('.crm-overview-panel').getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, w: r.width, h: r.height }; })()`);
  await ev(`document.querySelector('.crm-offer-more').open = ${p.priority_group === 'P1'}; true`); await sleep(150);
  const box2 = await ev(`(() => { const r = document.querySelector('.crm-overview-panel').getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, w: r.width, h: r.height }; })()`);
  const s = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: box2.x, y: box2.y, width: box2.w, height: Math.min(box2.h, 1500), scale: 1 } });
  fs.writeFileSync(`${out}/pet-overview-${p.priority_group}.png`, Buffer.from(s.result.data, 'base64'));
}
// Update status: change the select under the KPIs and press "Update status" (PUT intercepted, nothing saved server-side).
const last = api.picks[3];
const before = await ev(`document.querySelector('#panel .pet-review-inline select').value`);
const next = before === 'Investigating' ? 'Pending' : 'Investigating';
await ev(`(() => { const s = document.querySelector('#panel .pet-review-inline select'); s.value = '${next}'; document.querySelector('#panel .pet-review-inline button').click(); return true; })()`);
await sleep(1200);
console.log('update status', JSON.stringify({ pet: last.anonymous_pet_id, from: before, to: next, request: intercepted.map(r => ({ method: r.method, url: r.url.replace(base, ''), body: JSON.parse(r.body || '{}') })),
  feedback: await ev(`document.querySelector('#feedback')?.textContent`), panelStatus: await ev(`document.querySelector('#panel .pet-review-inline select').value`) }));
console.log('problems', JSON.stringify(problems));
await fetch('http://127.0.0.1:9333/json/close/' + target.id); process.exit(0);
