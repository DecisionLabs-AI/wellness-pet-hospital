'use strict';
const by = id => document.getElementById(id);
const ops = location.pathname === '/crm';
const count = n => Number(n).toLocaleString('en-US');
const money = n => 'THB ' + Number(n).toLocaleString('en-US', {maximumFractionDigits:2});
const pct = (n, digits=1) => (n * 100).toFixed(digits) + '%';
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const priorities = {
  P1: ['High risk · High value', 'Review first for potentially appropriate follow-up'],
  P2: ['High risk · Lower value', 'Review for proportionate follow-up'],
  P3: ['Lower risk · High value', 'Maintain the relationship and monitor'],
  P4: ['Lower risk · Lower value', 'Monitor through routine care'],
};
const states = ['Pending', 'Investigating', 'Reviewed', 'No action'];
const lanes = [['To review',['Pending']],['In progress',['Investigating']],['Closed',['Reviewed','No action']]];
const priorityLabels = {P1:'Review first', P2:'Selective review', P3:'Maintain relationship', P4:'Routine monitoring'};
// Pet Overview (CRM detail). Every value comes from /api/crm: the verified score snapshot plus pet name / birth date
// from dim_pet. Missing values are shown as "not available", never estimated. The recommendation text is the
// snapshot's rule-based recommended_review_action (priority policy), not live AI output.
const SPARKLE = '<svg class="crm-offer-icon" viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><path d="M10 6Q10 14 18 14Q10 14 10 22Q10 14 2 14Q10 14 10 6Z"/><path d="M18 1.7Q18 5.5 21.8 5.5Q18 5.5 18 9.3Q18 5.5 14.2 5.5Q18 5.5 18 1.7Z"/></svg>';
const MONTH_NAMES = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
function readableDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? '');
  return m ? `${Number(m[3])} ${MONTH_NAMES[m[2]-1]} ${m[1]}` : null;
}
function ageAt(birth, at) {
  const b = /^(\d{4})-(\d{2})-(\d{2})/.exec(birth ?? ''), t = /^(\d{4})-(\d{2})-(\d{2})/.exec(at ?? '');
  if (!b || !t) return null;
  const months = (t[1]-b[1])*12 + (t[2]-b[2]) - (Number(t[3]) < Number(b[3]) ? 1 : 0);
  if (months < 0) return null;
  return months < 12 ? `${months} mo` : `${Math.floor(months/12)} yr ${months%12} mo`;
}
function recommendation(p, rule) {
  // Display split only (wording unchanged): "Manual review first — check consent…" → title + sentence.
  const action = String(p.recommended_review_action ?? '').trim();
  const match = /^(.+?)(?: — |; )(.+)$/.exec(action);
  const sentence = t => t.charAt(0).toUpperCase() + t.slice(1);
  if (action) return match
    ? {title: match[1], text: sentence(match[2])}
    : {title: action.replace(/[.;]$/, ''), text: rule ? rule[1] + '.' : ''};
  return {title: 'Staff review for personalized follow-up', text: rule ? rule[1] + '.' : 'Review the case before deciding on follow-up.'};
}
function crmPetOverview(p, d, statusControl = '') {
  const priority = p.priority_group;
  const rule = priorities[priority];
  const days = n => n == null ? '—' : `${n} days`;
  const threshold = p.personalized_threshold_days;
  const predictedOn = d.score_as_of_date ?? d.as_of;
  const age = ageAt(p.birth_date, predictedOn);
  // undefined = the server process predates the pet-profile API (restart needed); false = warehouse unreachable.
  const na = d.pet_profiles_available === undefined
    ? '<span class="pet-na" title="The running server does not send pet name/age yet. Restart the app server (./run.sh).">not loaded · restart server</span>'
    : '<span class="pet-na">not available</span>';
  const services = String(p.service_history_latest_5_catalog_items_asof_anchor ?? '').split(';').map(x => x.trim()).filter(Boolean);
  const rec = recommendation(p, rule);
  const kpi = (label, value) => `<div class="pet-kpi"><small>${esc(label)}</small><strong>${esc(value)}</strong></div>`;
  return `<div class="pet-overview">
    <div class="pet-id-row"><h3 tabindex="-1">${esc(p.anonymous_pet_id)}</h3>${rule ? `<span class="badge ${priority.toLowerCase()}">${priority} · ${priorityLabels[priority]}</span>` : ''}</div>
    <p class="pet-identity">Pet name ${p.pet_name ? `<b>${esc(p.pet_name)}</b>` : na} · Age at prediction ${age ? `<b>${esc(age)}</b>` : na}</p>
    <p class="sub">Historical prediction · ${esc(readableDate(predictedOn) ?? '—')}</p>
    <div class="pet-kpis">${kpi('Non-return Risk Score', p.predicted_personalized_nonreturn_risk == null ? '—' : pct(p.predicted_personalized_nonreturn_risk))}
    ${kpi('Observed Historical Value', p.total_historical_revenue == null ? '—' : money(p.total_historical_revenue))}
    ${kpi('Days Since Last Visit', days(p.days_since_last_visit_at_anchor))}
    ${kpi('Personalized Gap Threshold', days(threshold == null ? null : Number(threshold).toFixed(1)))}</div>
    ${statusControl}
    <section class="crm-offer"><h4>${SPARKLE}AI-Assisted Personalized Retention Offer</h4>
    <p class="crm-offer-sub">Recommended Retention Approach</p>
    <strong class="crm-offer-title">${esc(rec.title)}</strong>
    ${rec.text ? `<p class="crm-offer-text">${esc(rec.text)}</p>` : ''}
    <p class="crm-offer-note">Rule-based recommendation from the verified CRM snapshot (priority policy), not generated live by AI. Staff review is required before any contact.</p>
    <details class="crm-offer-more"><summary>Rationale &amp; offer details</summary><ul>
      <li><b>Priority:</b> ${rule ? `${esc(priority)} · ${esc(rule[0])}` : 'Not supplied'}</li>
      <li><b>Visit timing:</b> ${esc(days(p.days_since_last_visit_at_anchor))} since the last visit vs a personalized gap threshold of ${esc(days(threshold == null ? null : Number(threshold).toFixed(1)))}</li>
      <li><b>Recent services</b> (latest ${services.length || 0}, as of ${esc(readableDate(predictedOn) ?? '—')}): ${services.length ? esc(services.join('; ')) : 'not available'}</li>
      <li><b>Promotion:</b> No verified promotion available.</li>
      <li>Check clinical context and communication consent before outreach.</li></ul></details></section>
    <details class="crm-disclosure"><summary>View visit history</summary><div class="ledger">${tile('Last qualifying visit',p.last_qualifying_visit_date ?? '—')}${tile('Personalized gap threshold',days(threshold == null ? null : Number(threshold).toFixed(1)))}</div></details>
    <details class="crm-disclosure"><summary>How priority is assigned</summary><p>Priority combines the model’s risk tier with observed historical value. The dashboard displays the priority assigned in the verified snapshot.</p><div class="decision">${Object.entries(priorities).map(([key, label]) => `<p>${badge(key)} ${esc(label[0])}</p>`).join('')}</div></details></div>`;
}
const badge = p => priorities[p] ? `<span class="badge ${p.toLowerCase()}">${p}</span>` : '—';
const stat = (label,v,detail='',em=false) => `<div class="stat${em?' emphasis':''}"><span>${esc(label)}</span><strong>${esc(v)}</strong><small>${esc(detail)}</small></div>`;
const tile = (k,v) => `<div class="tile"><small>${esc(k)}</small><strong>${esc(v)}</strong></div>`;
const box = (heading,body) => `<section class="box"><h2>${heading}</h2>${body}</section>`;
const table = (heads, rows) => `<table><thead><tr>${heads.map(x=>`<th scope="col">${x}</th>`).join('')}</tr></thead>
  <tbody>${rows.join('')}</tbody></table>`;
const simpleRow = cells => `<tr>${cells.map(c=>`<td>${esc(c)}</td>`).join('')}</tr>`;
const options = (items,selected='') => items.map(([v,label])=>`<option value="${esc(v)}"${v===selected?' selected':''}>${esc(label)}</option>`).join('');

by('title').textContent = ops ? 'CRM Operations' : 'Management';
// Shared sidebar (identical markup/CSS for both portals); only labels and the static outline icon differ.
const SIDE_ICONS = {
  management: '<svg class="side-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/></svg>',
  crm: '<svg class="side-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="8" height="4" x="8" y="2" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M12 11h4"/><path d="M12 16h4"/><path d="M8 11h.01"/><path d="M8 16h.01"/></svg>',
};
by('side-subtitle').textContent = ops ? 'CRM Operations' : 'Business Analytics';
by('nav-page').setAttribute('href', location.pathname);
by('nav-icon').innerHTML = SIDE_ICONS[ops ? 'crm' : 'management'];
by('nav-label').textContent = ops ? 'CRM Operations' : 'Management';
by('role-name').textContent = ops ? 'OPS / CRM' : 'Management';
by('role-team').textContent = ops ? 'OPS/CRM Team' : 'Business Team';
by('subtitle').textContent = ops ? 'Review priorities and record a staff decision.' : 'Retention and operational performance.';
// The single "Data as of" indicator. Management: latest verified DWH coverage (/api/management data_as_of).
// CRM: coverage of the published CRM queue (queue_as_of_date), not the model scoring cutoff. API dates only.
const MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const dataAsOf = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso ?? ''); return 'Data as of: ' + (m ? `${m[3]} ${MONTHS[m[2]-1]} ${m[1]}` : '—'); };
by('scope').textContent = dataAsOf(null);

async function api(path, options) {
  const res = await fetch(path, options);
  if (res.status === 401) { location.assign('/login'); throw Error('Sign in again.'); }
  const body = await res.json();
  if (!res.ok) throw Error(typeof body.detail === 'string' ? body.detail : 'Request failed.');
  return body;
}

function management(d) {
  if (!/สุขุมวิท|sukhumvit/i.test(d.selected_branch?.branch_name ?? '')) {
    throw Error('Sukhumvit metrics are unavailable. No all-branch data is shown.');
  }
  by('scope').textContent = dataAsOf(d.data_as_of);
  const r=d.retention, absent=r.eligible-r.returned;
  const branchName=d.selected_branch.branch_name;
  const share=n=>r.eligible?pct(n/r.eligible,2):'—';
  const rows = series => series.map(b=>simpleRow([b.bucket,count(b.visits),money(b.revenue_cents/100)]));
  const scoring = d.crm_scoring;
  const original = scoring?.original, active = scoring?.actionable;
  const number = n => n == null ? '—' : count(n);
  by('dashboard').innerHTML = `
    <section class="box"><div class="bar"><div><h2>Business Retention Baseline</h2>
    <p class="sub">365-day return cohort · ${esc(branchName)}</p></div>
    <div class="row"><label>Branch<select id="management-branch" disabled><option>${esc(branchName)}</option></select></label></div></div>
    <div class="stats baseline">${stat('No return within 365 days',share(absent),count(absent)+' pets',true)}
    ${stat('Returned within 365 days',share(r.returned),count(r.returned)+' pets')}${stat('Cohort-eligible pets',count(r.eligible),'Full 365-day observation window')}</div>
    <p class="help">A later completed visit within 365 days ${d.selected_branch ? 'at the selected branch ' : ''}counts as a return. This cohort is distinct from the personalized risk model.</p></section>
    <section class="box"><div class="bar"><div><h2>AI-Driven CRM Prioritization</h2><p class="sub">Sukhumvit · Aggregate only</p></div><span class="tag">${esc(scoring?.model_version ?? "No verified snapshot")}</span></div>
    <div class="stats">${stat('Originally scored pets',number(original?.pets))}${stat('Originally high-risk pets',number(original?.high_risk))}${stat('Actionable follow-ups',number(active?.pets),'',true)}${stat('Returned since scoring',number(scoring?.returned))}</div>
    <p class="help">Score cutoff: ${esc(scoring?.score_as_of_date ?? '—')} · Scored: ${esc(scoring?.scored_at ?? '—')} · Queue through: ${esc(scoring?.queue_as_of_date ?? 'Not refreshed')} · Queue updated: ${esc(scoring?.queue_updated_at ?? '—')}</p>
    <p class="help">Observed historical value: ${original ? money(original.historical_value) : '—'} (original cohort) · ${active ? money(active.historical_value) : '—'} (actionable queue).</p></section>
    <div class="lower">
    ${box('CRM Priority Distribution',`<p class="sub">Risk × historical value</p><div class="matrix">${['P2','P1','P4','P3'].map(p=>`<div class="tile"><div class="row">${badge(p)}<small>${priorities[p][0]}</small></div><div class="num">${number(original?.priorities[p])}</div><small>Actionable: ${number(active?.priorities[p])}</small></div>`).join('')}</div>`)}
    ${box('Management Decision',`<div class="decision">${Object.entries(priorities).map(([p,rule])=>`<p>${badge(p)} ${rule[1]}.</p>`).join('')}</div><p class="help">CRM priorities combine predicted risk and observed historical value. Staff review each case before deciding on follow-up; queue access is handled by OPS/CRM.</p>`)}
    </div>
    ${box('Business performance',`<div class="stats baseline">${stat('Visits',count(d.totals.visits))}${stat('Net billed revenue',money(d.totals.revenue_cents/100),'Invoice lines · not cash collected',true)}</div>`)}
    <div class="lower">${box('Monthly performance',`<div class="scrolltable">${table(['Month','Visits','Net billed'],rows(d.trend))}</div>`)}
    ${box('Branch performance',`<div class="scrolltable">${table(['Branch','Visits','Net billed'],rows(d.branches))}</div>`)}</div>`;
  window.wellnessDashboard = Object.freeze({page:'management', data:d});
}

function crm(d) {
  const branches = Array.isArray(d.branch_options) ? d.branch_options : [];
  const snapshotAvailable = d.snapshot_available ?? (Boolean(d.run_id) && Array.isArray(d.pets));
  by('scope').textContent = dataAsOf(snapshotAvailable ? d.queue_as_of_date : null);
  const branchBar = `<div class="bar notice"><div><strong>${esc(d.branch)} · ${snapshotAvailable ? 'Verified ML snapshot' : 'No verified snapshot'}</strong>
    <p class="help">Score cutoff: ${esc(d.score_as_of_date ?? d.as_of ?? '—')} · Scored: ${esc(d.scored_at ?? '—')} · Queue through: ${esc(d.queue_as_of_date ?? 'Not refreshed')} · Queue updated: ${esc(d.queue_updated_at ?? '—')} · ${esc(d.model_version ?? '—')}</p></div>
    ${branches.length ? `<label>Branch<select id="crm-branch">${options(branches.map(b=>[String(b.branch_id),b.branch_name]),String(d.selected_branch_id))}</select></label>` : '<p class="help">Branch switching is currently unavailable.</p>'}</div>`;
  by('dashboard').innerHTML = branchBar + (!snapshotAvailable
    ? '<p class="box empty">No verified CRM scores have been published for this branch. Select a branch with a published snapshot to view its queue.</p>'
    : `
    <p class="notice" id="feedback" role="status"></p>
    <section class="box" id="filterbox"><h2>${esc(d.branch)} · Pet Queue</h2><p class="sub">Filter the priority queue, review a pet’s history, and record the staff decision.</p>
    <p class="help">CRM priorities combine predicted risk and observed historical value. Staff review each case before deciding on follow-up.</p>
    <div class="filters">
      <label>Queue view<select id="queue-view">${options([['active','Active follow-up'],['returned','Returned after scoring'],['history','All scored pets']], d.queue_as_of_date ? 'active' : 'history')}</select></label>
      <label>Search Pet ID<input type="search" id="search" placeholder="e.g. PET_00001"></label>
      <label>Priority<select id="priority">${options([['','All priorities'],...Object.keys(priorities).map(p=>[p,p])])}</select></label>
      <label>Risk tier<select id="risk">${options([['','All risk levels'],['high','High risk'],['lower','Lower risk']])}</select></label>
      <label>Review status<select id="review-state">${options([['','All statuses'],...states.map(s=>[s,s])])}</select></label>
      <label>Visit recency<select id="recency">${options([['','Any recency'],['under30','Under 30 days'],['30to60','30–60 days'],['over60','Over 60 days']])}</select></label>
      <label>Sort by<select id="sort">${options([['risk','Risk: high to low'],['value','Value: high to low']])}</select></label>
    </div><div class="controls"><div class="buttons"><button class="btn" id="kanban">Kanban Board</button><button class="btn" id="list">List Pets View</button>
    <button class="btn" id="clear-filters">Clear filters</button></div><strong id="counter" aria-live="polite"></strong></div></section>
    <div class="workspace" id="workspace"><section id="work" aria-label="Filtered pets"></section><aside class="box crm-overview-panel"><h2>Pet Overview</h2><div id="panel"></div></aside></div>
    <section class="box full" id="full" hidden><button class="btn" id="back">← Back to CRM workspace</button><h2>Full Pet Detail</h2><div id="detail"></div></section>`);
  const branchFilter = by('crm-branch');
  if (branchFilter) branchFilter.onchange = (event) => location.assign('/crm?' + new URLSearchParams({branch_id:event.target.value}));
  if (!snapshotAvailable) { window.wellnessDashboard = Object.freeze({page:'crm', data:d, snapshotAvailable:false}); return; }
  const ids=['search','priority','risk','review-state','recency','sort','queue-view'];
  const reviews=d.reviews;
  const status=p=>reviews[p.anonymous_pet_id]?.status || 'Pending';
  const risk=p=>p.predicted_personalized_nonreturn_risk;
  const value=p=>p.total_historical_revenue;
  const age=p=>p.days_since_last_visit_at_anchor;
  let selected=null, view='kanban', full=false, saving=false, limit=12;

  function filtered(overrides={}) {
    const [query,priority,riskTier,state,recency,sort,queueView]=ids.map(id=>overrides[id] ?? by(id).value);
    return d.pets.filter(p=>p.anonymous_pet_id.toLowerCase().includes(query.trim().toLowerCase())
      && (queueView==='history' || (queueView==='returned' ? Boolean(p.returned_on) : p.is_actionable))
      && (!priority || p.priority_group===priority)
      && (!riskTier || Boolean(p.is_high_risk)===(riskTier==='high'))
      && (!state || status(p)===state)
      && (!recency || (age(p)!=null && (recency==='under30'?age(p)<30:recency==='30to60'?age(p)>=30&&age(p)<=60:age(p)>60))))
      .sort((a,b)=>sort==='value'?value(b)-value(a):risk(b)-risk(a));
  }
  function card(p) {
    const id=esc(p.anonymous_pet_id);
    return `<article class="petcard ${selected===p.anonymous_pet_id?'selected':''}" draggable="true" data-pet="${id}" title="Drag to another column to change the review status"><div class="bar">${badge(p.priority_group)}<small>${esc(age(p))}d recency</small></div>
      <button class="pick" data-select="${id}">${id}</button><p class="help">Risk <b>${pct(risk(p))}</b><br>Value <b>${money(value(p))}</b></p>
      <span class="tag">${esc(status(p))}</span><button class="linkbtn" data-open="${id}">Open detail page →</button></article>`;
  }
  const more = n => n>limit ? '<button class="linkbtn" type="button" data-more>Show more</button>' : '';
  function board(pets) {
    return '<div class="board">'+lanes.map(([label,statuses])=>{
      const subset=pets.filter(p=>statuses.includes(status(p)));
      // Drop zones (visible only while dragging): one per review status, so "Closed" asks Reviewed vs No action.
      const zones=`<div class="drop-zones">${statuses.map(st=>`<div class="drop-zone" data-drop-status="${esc(st)}">Move to ${esc(st)}</div>`).join('')}</div>`;
      return `<section class="lane"><div class="bar"><h3>${label}</h3><span class="tag">${count(subset.length)}</span></div><small>${statuses.join(' · ')}</small>
        ${zones}${subset.length?subset.slice(0,limit).map(card).join(''):'<p class="empty">No pets in this group.</p>'}${more(subset.length)}</section>`;
    }).join('')+'</div>';
  }
  function list(pets) {
    return `<div class="box scrolltable">${table(['Pet ID','Risk','Historical value','Priority','Review status','Detail'],pets.slice(0,limit).map(p=>{
      const id=esc(p.anonymous_pet_id);
      return `<tr class="${p.anonymous_pet_id===selected?'current':''}"><td><button class="pick" data-select="${id}">${id}</button></td>
        <td>${pct(risk(p))}</td><td>${money(value(p))}</td><td>${badge(p.priority_group)}</td><td>${esc(status(p))}</td><td><button class="linkbtn" data-open="${id}">Open</button></td></tr>`;
    }))}${more(pets.length)}</div>`;
  }
  function review(p) {
    const id=esc(p.anonymous_pet_id), previous=reviews[p.anonymous_pet_id];
    // Review status + Update status sit under the KPI cards; they belong to the same review form (form="…"),
    // so one submit still saves status and notes together exactly as before.
    const formId=`review-${id}`;
    const statusControl=`<div class="pet-review-inline"><label>Review status<select name="status" form="${formId}">${options(states.map(s=>[s,s]),status(p))}</select></label><button class="btn" type="submit" form="${formId}">Update status</button></div>`;
    return `${p.returned_on ? `<p class="notice">Returned on ${esc(p.returned_on)} · Excluded from active follow-up</p>` : ''}${crmPetOverview(p,d,statusControl)}<form class="review crm-review-form" id="${formId}" data-review="${id}"><h3>Staff review</h3>
      <p class="help">Check clinical context and communication consent before outreach.</p>
      ${full&&previous?.reviewed_at?`<div class="fields">${tile('Last reviewed',previous.reviewed_at)}</div>`:''}
      <label>CRM notes<textarea name="note" maxlength="500" rows="3">${esc(previous?.note ?? '')}</textarea></label>
      <div class="buttons"><button class="btn primary" type="submit">Save review</button>${full?'':`<button type="button" class="btn" data-open="${id}">Full detail page →</button>`}</div>
      <p class="help" data-review-result role="status"></p></form>`;
  }
  function render() {
    const pets=filtered();
    if(!full && !pets.some(p=>p.anonymous_pet_id===selected)) selected=pets[0]?.anonymous_pet_id ?? null;
    by('counter').textContent=`Showing ${count(pets.length)} of ${count(d.pets.length)} pets`;
    by('filterbox').hidden=by('workspace').hidden=full;
    by('full').hidden=!full;
    for(const id of ['kanban','list']){
      by(id).classList.toggle('active',view===id);
      by(id).setAttribute('aria-pressed',String(view===id));
    }
    by('work').innerHTML=pets.length?(view==='kanban'?board(pets):list(pets)):'<p class="box empty">No pets match these filters.</p>';
    const p=d.pets.find(p=>p.anonymous_pet_id===selected);
    by('panel').innerHTML=!full&&p?review(p):'<p class="empty">No pet selected.</p>';
    by('detail').innerHTML=full&&p?review(p):'';
  }
  function reset() {limit=12;render();}
  ids.forEach(id=>by(id).addEventListener(id==='search'?'input':'change',reset));
  by('clear-filters').onclick=()=>{ids.forEach(id=>{if(id==='search')by(id).value='';else by(id).selectedIndex=0;});reset();};
  for(const id of ['kanban','list']) by(id).onclick=()=>{view=id;reset();};
  by('back').onclick=()=>{if(!saving){full=false;render();by('filterbox').scrollIntoView({block:'nearest'});}};
  by('dashboard').addEventListener('click',e=>{
    const button=e.target.closest('[data-select],[data-open],[data-more]');
    if(!button || saving) return;
    if(button.hasAttribute('data-more')){limit+=12;render();return;}
    selected=button.dataset.open || button.dataset.select;
    full=Boolean(button.dataset.open);
    render();by(full?'full':'panel').scrollIntoView({block:'nearest'});
  });
  // Kanban drag & drop: saves the review status through the same API as "Update status", keeping the CRM note.
  let dragged=null;
  const boardEl=()=>document.querySelector('#work .board');
  by('dashboard').addEventListener('dragstart',e=>{
    const cardEl=e.target.closest?.('.petcard[data-pet]');
    if(!cardEl||saving){e.preventDefault?.();return;}
    dragged=cardEl.dataset.pet;
    e.dataTransfer.effectAllowed='move';
    e.dataTransfer.setData('text/plain',dragged);
    cardEl.classList.add('is-dragging');
    boardEl()?.classList.add('dragging');
    const current=reviews[dragged]?.status||'Pending';
    document.querySelectorAll('[data-drop-status]').forEach(z=>z.classList.toggle('current',z.dataset.dropStatus===current));
  });
  by('dashboard').addEventListener('dragend',()=>{
    dragged=null;
    boardEl()?.classList.remove('dragging');
    document.querySelectorAll('.is-dragging,.drop-zone.over').forEach(el=>el.classList.remove('is-dragging','over'));
  });
  by('dashboard').addEventListener('dragover',e=>{
    const zone=e.target.closest?.('[data-drop-status]');
    if(!zone||!dragged)return;
    e.preventDefault();e.dataTransfer.dropEffect='move';
    document.querySelectorAll('.drop-zone.over').forEach(z=>z!==zone&&z.classList.remove('over'));
    zone.classList.add('over');
  });
  by('dashboard').addEventListener('drop',async e=>{
    const zone=e.target.closest?.('[data-drop-status]');
    if(!zone||!dragged)return;
    e.preventDefault();
    const id=dragged, next=zone.dataset.dropStatus, previous=reviews[id];
    boardEl()?.classList.remove('dragging');
    if(saving||(previous?.status||'Pending')===next)return;
    saving=true;by('feedback').textContent=`Saving ${id} → ${next}…`;
    try{
      const fields={status:next,note:previous?.note??''};
      await api('/api/crm/reviews/'+encodeURIComponent(id),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({...fields,run_id:d.run_id})});
      reviews[id]={...previous,...fields};
      selected=id;
      render();by('feedback').textContent=`${id} moved to ${next}. Review saved. No message sent.`;
    }catch(error){by('feedback').textContent=error.message;}
    finally{saving=false;}
  });
  by('dashboard').addEventListener('submit',async e=>{
    const form=e.target;
    if(!form.matches('[data-review]'))return;
    e.preventDefault();
    if(saving)return;
    const button=e.submitter||form.querySelector('[type=submit]');
    const result=form.querySelector('[data-review-result]');
    const id=form.dataset.review;
    const fields=Object.fromEntries(new FormData(form));
    saving=button.disabled=true;
    result.textContent='Saving review…';by('feedback').textContent='';
    try{
      await api('/api/crm/reviews/'+encodeURIComponent(id),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({...fields,run_id:d.run_id})});
      reviews[id]={...reviews[id],...fields};
      render();by('feedback').textContent='Review saved. No message sent.';
    }catch(error){(result.isConnected?result:by('feedback')).textContent=error.message;}
    finally{saving=button.disabled=false;}
  });
  render();
  // Read-only bridge for the predefined Q&A: the same pets and the same filter predicate as the queue above.
  const activeFilters = () => ['search','priority','risk','review-state','recency'].map(id => {
    const el = by(id), value = el.value.trim();
    if (!value) return null;
    return el.closest('label').firstChild.textContent.trim() + ': ' + (el.tagName === 'SELECT' ? el.selectedOptions[0].text : value);
  }).filter(Boolean);
  window.wellnessDashboard = Object.freeze({page:'crm', data:d, snapshotAvailable:true, pets:overrides=>filtered(overrides), activeFilters});
}

const crmBranch = ops ? new URLSearchParams(location.search).get('branch_id') : null;
api(ops?'/api/crm'+(crmBranch ? '?' + new URLSearchParams({branch_id:crmBranch}) : ''):'/api/management').then(ops?crm:management).catch(error=>{by('status').textContent=error.message;window.wellnessDashboard=Object.freeze({error:error.message});});
