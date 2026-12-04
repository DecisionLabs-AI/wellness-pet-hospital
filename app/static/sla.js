// SLA Monitoring (Monitoring page): summary cards, summary table, source-file details. Manual checks only: opening Monitoring, changing the load date, or
// pressing "Run SLA check" calls POST /api/sla/check. No timers, schedulers or alerts.
let slaRequest = 0;
let slaLoadDate = null;
const SLA_CLASS = { 'ON TIME': 'on-time', PENDING: 'pending', BREACHED: 'breached', LATE: 'late', UNKNOWN: 'unknown' };

async function loadSla(loadDate) {
  const panel = $('slaPanel');
  if (!panel) return;
  const requestId = ++slaRequest;
  if (loadDate) slaLoadDate = loadDate;
  panel.classList.add('sla-loading');
  if (!panel.dataset.rendered) panel.innerHTML = '<p class="muted sla-empty">Running SLA check…</p>';
  try {
    const data = await api('/api/sla/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ load_date: slaLoadDate }),
    });
    if (requestId !== slaRequest) return;
    slaLoadDate = data.load_date;
    panel.innerHTML = renderSla(data);
    panel.dataset.rendered = '1';
  } catch (error) {
    if (requestId === slaRequest) panel.innerHTML = slaHeader(null) + `<p class="muted sla-empty">SLA check unavailable: ${esc(error.message)}</p>`;
  } finally {
    if (requestId === slaRequest) panel.classList.remove('sla-loading');
  }
}

function slaZoned(value, zone, withDate = true) {
  if (!value) return null;
  const options = { timeZone: zone, hour: '2-digit', minute: '2-digit', hour12: false };
  if (withDate) Object.assign(options, { day: 'numeric', month: 'short' });
  return new Intl.DateTimeFormat('en-GB', options).format(new Date(value));
}

function slaDuration(seconds) {
  if (seconds == null) return null;
  const minutes = Math.round(seconds / 60);
  if (minutes < 1) return '<1m';
  const d = Math.floor(minutes / 1440), h = Math.floor((minutes % 1440) / 60), m = minutes % 60;
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`;
}

// Display labels only: the backend status is unchanged (ON TIME → MET; BREACHED = past target and still not
// complete → LATE, styled red and noted "still open").
const SLA_LABEL = { 'ON TIME': 'MET', PENDING: 'PENDING', BREACHED: 'LATE', LATE: 'LATE', UNKNOWN: 'UNKNOWN' };

function slaPill(status) {
  return `<span class="sla-pill ${SLA_CLASS[status] || 'unknown'}" title="Recorded status: ${esc(status)}">${esc(SLA_LABEL[status] || status)}</span>`;
}

function slaHeader(data) {
  const meta = data
    ? `Load date ${esc(data.load_date)} · delivered ${esc(data.delivery_date)} (T-${esc(data.config.delivery_offset_days)}) · ${esc(data.timezone)} · checked ${esc(slaZoned(data.checked_at, data.timezone))}`
    : 'Manual checks only';
  return `<div class="sla-head"><div><h3>SLA Monitoring</h3><p>${meta}</p></div>
    <div class="sla-controls"><label>Load date<input id="slaLoadDate" type="date" value="${esc(data?.load_date ?? slaLoadDate ?? '')}" onchange="loadSla(this.value)"></label>
    <button class="action" onclick="loadSla()">↻ Run SLA check</button></div></div>`;
}

// Actual time with its evidence type. "Recorded" = completion/arrival time stored by the system;
// "Observed" = time an SLA check saw the state (not an arrival time). Nothing is inferred.
function slaActual(card, zone) {
  if (card.completed_at) return { text: slaZoned(card.completed_at, zone), kind: 'recorded', note: card.basis || 'Recorded completion time' };
  if (card.status === 'LATE' && card.observed_after)
    return { text: `after ${slaZoned(card.observed_after, zone)}`, kind: 'observed', note: 'Arrival time not recorded · seen missing after the deadline' };
  if (card.observed_by) return { text: `by ${slaZoned(card.observed_by, zone)}`, kind: 'observed', note: 'Observation time, not arrival time' };
  return { text: '—', kind: null, note: card.status === 'PENDING' ? 'Not complete yet' : card.status === 'BREACHED' ? 'Not complete · still open' : card.basis || 'Completion time not recorded' };
}

function slaDelay(card) {
  if (card.status === 'ON TIME') return 'On time';
  if (card.status === 'PENDING' || card.delay_seconds == null) return '—';
  return `${card.delay_is_minimum ? '≥ ' : '+'}${slaDuration(card.delay_seconds)}`;
}

function slaEvidence(kind) {
  return kind ? `<span class="sla-evidence ${kind}">${kind === 'recorded' ? 'Recorded' : 'Observed'}</span>` : '';
}

function slaCard(card, zone) {
  const actual = slaActual(card, zone);
  const cause = card.cause
    ? `<p class="sla-cause"><b>${esc(card.cause)}</b>${card.processing_seconds != null ? ` · processing ${esc(slaDuration(card.processing_seconds))} (window ${esc(slaDuration(card.processing_window_seconds))})` : ''}</p>`
    : '';
  return `<article class="sla-card ${SLA_CLASS[card.status] || 'unknown'}">
    <div class="sla-card-head"><h4>${esc(card.name)}</h4>${slaPill(card.status)}</div>
    <div class="sla-card-main"><b>${esc(actual.text)}</b>${slaEvidence(actual.kind)}<span>target ${esc(slaZoned(card.target, zone, false))} · ${esc(slaDelay(card))}</span></div>
    <p class="sla-detail">${esc(card.detail)}</p>${cause}</article>`;
}

function slaTable(data) {
  const zone = data.timezone;
  const rows = data.slas.map((card) => {
    const actual = slaActual(card, zone);
    return `<tr class="sla-tr ${SLA_CLASS[card.status] || 'unknown'}"><td><b>${esc(card.name)}</b><small>${esc(card.description)}</small></td>
      <td>${esc(slaZoned(card.target, zone))}</td>
      <td><span class="sla-actual-time">${esc(actual.text)}</span>${slaEvidence(actual.kind)}<small>${esc(actual.note)}</small></td>
      <td class="sla-delay">${esc(slaDelay(card))}</td><td>${slaPill(card.status)}</td></tr>`;
  }).join('');
  return `<div class="table-panel sla-summary"><table><thead><tr><th>SLA</th><th>Target Time</th><th>Actual Time</th><th>Delay</th><th>Status</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="sla-legend"><span><span class="sla-evidence recorded">Recorded</span> stored arrival / completion time</span><span><span class="sla-evidence observed">Observed</span> time an SLA check saw the state, not an arrival time</span><span>≥ = minimum delay</span></p>`;
}

function slaSources(data) {
  const zone = data.timezone, src = data.sources;
  const rows = src.files.map((file) => `<tr><td>${esc(file.file)}${file.ambiguous ? ' <small>(duplicate name)</small>' : ''}</td><td>${slaPill(file.status)}</td>
    <td>${file.arrival_at ? `${esc(slaZoned(file.arrival_at, zone))}<small>${esc(file.arrival_basis)}</small>`
      : file.replaced_at ? `<span class="muted">Not recorded</span><small>Replaced ${esc(slaZoned(file.replaced_at, zone))}; first delivery earlier</small>` : '<span class="muted">Not recorded</span>'}</td>
    <td>${esc(slaZoned(file.first_read_at, zone) ?? '—')}</td>
    <td>${esc(slaZoned(file.first_seen_at, zone) ?? '—')}</td><td>${esc(slaZoned(file.last_missing_at, zone) ?? '—')}</td>
    <td>${esc(slaZoned(file.modified_at, zone) ?? '—')}</td><td>${file.size == null ? '—' : esc((file.size / 1024).toFixed(1) + ' KB')}</td><td>${esc(file.validation)}</td></tr>`).join('');
  return `<details class="sla-sources"><summary>Source delivery · ${esc(src.present)}/${esc(src.required)} required files${src.storage_error ? ' · storage metadata unavailable' : ''}</summary>
    <p class="muted">Arrival = storage metadata. A file replaced after the pipeline first read it has no recorded first-delivery time. First read by pipeline / first seen / last seen missing are observations (not arrival). Validation = latest RAW → STG result for this load date.</p>
    <div class="table-panel"><table><thead><tr><th>File</th><th>SLA</th><th>Arrival</th><th>First read by pipeline</th><th>First seen</th><th>Last seen missing</th><th>Modified</th><th>Size</th><th>RAW → STG</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function renderSla(data) {
  return `${slaHeader(data)}<div class="sla-cards">${data.slas.map((card) => slaCard(card, data.timezone)).join('')}</div>${slaTable(data)}${slaSources(data)}`;
}
