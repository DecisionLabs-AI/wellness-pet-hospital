// Pipeline data quality (warehouse freshness, contract reconciliation, RAW volume), shown under Monitoring.
let dataQualityRequest = 0;
const dqNumber = value => value == null ? '—' : Number(value).toLocaleString();
const dqShow = (title, inner) => `<section class="panel"><div class="panel-heading"><h3>${title}</h3></div>${inner}</section>`;
const dqTable = (head, body) => `<div class="table-panel"><table><thead><tr>${head.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;

async function loadDataQuality() {
  const requestId = ++dataQualityRequest;
  const panel = $('dataQualityContent');
  panel.textContent = 'Checking Supabase schema, verified loads and volume history…';
  try {
    const data = await api('/api/observability');
    if (requestId !== dataQualityRequest) return;
    panel.innerHTML = `<div class="dq-actions"><button class="action" onclick="loadDataQuality()">↻ Refresh</button></div>` + renderPipelineQuality(data);
  } catch (error) {
    if (requestId === dataQualityRequest) panel.textContent = 'Data quality unavailable: ' + error.message + ' · Refresh to retry.';
  }
}

function renderPipelineQuality(data) {
  const drift = data.drift;
  const change = drift.relative_change == null ? '—' : (drift.relative_change * 100).toFixed(1) + '%';
  const valid = data.checks.filter(c => c.status === 'PASSED').length;
  const max = Math.max(1, ...data.trend.map(p => p.source_rows));
  const renderRows = data.checks.map(c => `<tr><td>${esc(c.table)}</td><td>${dqNumber(c.rows)}</td><td>${dqNumber(c.verified_rows)}</td>
      <td>${esc(c.through ?? '—')}</td><td>${esc(c.status)}</td><td>${esc(c.run_id ?? '—')}</td></tr>`).join('');
  const volume = [...data.trend].reverse().map(p => `<tr><td>${esc(p.load_date)}</td><td><meter min="0" max="${max}" value="${p.source_rows}" aria-label="Source rows for ${esc(p.load_date)}"></meter> ${dqNumber(p.source_rows)}</td>
      <td>${esc(p.run_id)}</td></tr>`).join('');
  return `<div class="metrics">
      <div class="metric"><small>Warehouse verified through</small><strong>${esc(data.through ?? 'Unverified')}</strong><small>${data.age_days == null ? '—' : dqNumber(data.age_days) + ' calendar days behind today'}</small></div>
      <div class="metric"><small>Schema and reconciliation</small><strong>${valid}/${data.checks.length}</strong><small>Schema matches contract</small></div>
      <div class="metric"><small>RAW volume drift</small><strong>${esc(drift.status.replaceAll('_', ' '))}</strong><small>${esc(change)} vs median of ${dqNumber(drift.baseline_days)} earlier load dates</small></div></div>
      <p class="muted">Checked ${esc(fmtDate(data.checked_at))}. Freshness shows data age; manual loads have no schedule SLA.</p>
      ${dqShow('Data quality', '<p class="muted">Required columns and primary keys are checked against the contract. Reconciliation compares current row counts and the last verified row and money totals.</p>' + dqTable(['Table', 'Current rows', 'Verified rows', 'Verified through', 'Result', 'Evidence run'], renderRows))}
      ${dqShow('RAW volume by load date', '<p class="muted">One full, reconciled run per date; partial runs and duplicate attempts are excluded. Review the latest partition when volume differs at least 30% from its baseline median.</p>' + dqTable(['Load date', 'Source rows', 'Evidence run'], volume || '<tr><td colspan="3">No successful full-run history.</td></tr>'))}`;
}
