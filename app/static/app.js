// Shared UI state and API/presentation helpers.
const state = {
  dags: [],
  runs: [],
  activeDag: null,
  activeRun: null,
  activeTask: null,
  detailHistory: [],
  detailHistoryLimit: 10,
  detailTab: 'grid',
  inspectorTab: 'details',
  dagFilter: 'all',
  currentPage: 'dags',
  autoRefresh: true,
  refreshTimer: null,
  refreshBusy: false,
  refreshError: '',
  lastRefreshed: {},
  viewVersion: 0,
  monitorData: null,
  monitorTaskFilter: 'issues',
  monitorTaskSearch: '',
  monitorTaskPage: 0,
  monitorTaskDetail: null,
  monitorTaskDetailTab: 'details',
  monitorTaskRequest: 0,
  monitorAlertTab: 'all',
  monitorAlertPage: 0,
  monitorIncludeBlocked: false,
  monitorDurationMode: 'dag',
  monitorRunDurationDag: '',
  monitorDurationDag: '',
  monitorDurationTask: '',
  monitorHistoryScope: 'all',
  monitorHistoryLimit: 10,
  monitorIncludeSkipped: false,
};
const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (char) =>
      ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
      })[char],
  );

async function api(path, options = {}) {
  const response = await fetch(path, {
    cache: 'no-store',
    signal: AbortSignal.timeout(15000),
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    if (response.status === 401 && typeof location !== 'undefined') location.assign('/login');
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || response.statusText);
  }
  return response.json();
}
function toast(message, error = false) {
  const element = $('toast');
  element.textContent = message;
  element.className = `toast show${error ? ' error' : ''}`;
  window.setTimeout(() => {
    element.className = 'toast';
  }, 4000);
}
function bangkokDate(offsetDays = 0) {
  const text = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Bangkok',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
  const value = new Date(`${text}T00:00:00+07:00`);
  value.setDate(value.getDate() + offsetDays);
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Bangkok',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(value);
}
function fmtDate(value, compact = false) {
  if (!value) return '—';
  return new Date(value).toLocaleString('en-GB', {
    timeZone: 'Asia/Bangkok',
    day: '2-digit',
    month: 'short',
    year: compact ? undefined : 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: compact ? undefined : '2-digit',
  });
}
function duration(ms) {
  if (ms == null) return '—';
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${(ms / 60000).toFixed(1)} min`;
}
function statusBadge(status = 'NOT_RUN') {
  const pulse = status === 'RUNNING' ? ` style="--status-pulse-delay:-${Date.now() % 1800}ms"` : '';
  return `<span class="status ${esc(status)}"${pulse}>${esc(status.replace('_', ' '))}</span>`;
}
// Translate technical failures into a short summary and actionable details.
function messageFields(message, label) {
  const match = String(message || '').match(new RegExp(`${label}=\\[([^\\]]*)\\]`));
  if (!match) return [];
  return match[1]
    .split(',')
    .map((value) => value.trim().replace(/^['"]|['"]$/g, ''))
    .filter(Boolean);
}
function issueExplanation({ phase, message, task_id: taskId }) {
  const text = String(message || 'No technical message was recorded.');
  const stage = String(phase || '').toUpperCase();
  const entity = taskId || 'this task';
  let title = 'Task failed';
  let cause = text;
  let fix = 'Open the technical details, correct the source data, then retry this task.';

  if (stage === 'DEPENDENCY' || text.includes('Blocked by incomplete dependencies')) {
    title = 'Not executed — waiting for an earlier check';
    cause = `${entity} was not processed because the batch preflight check failed in another source file.`;
    fix =
      'Fix the PRE-FLIGHT root-cause alerts first, then retry the failed batch. This task may not contain an error.';
  } else if (text.startsWith('Validation failed for ')) {
    title = 'File validation failed — no rows loaded';
    cause = text.split('\n')[0];
    fix =
      'Open Technical details for row numbers, columns and error codes. Correct the RAW file and retry this task. Previous STG output was not changed.';
  } else if (text.includes('Schema mismatch')) {
    const missing = messageFields(text, 'missing');
    const unexpected = messageFields(text, 'unexpected');
    title = 'CSV columns do not match the ingestion schema';
    const parts = [];
    if (missing.length)
      parts.push(`Missing column${missing.length > 1 ? 's' : ''}: ${missing.join(', ')}`);
    if (unexpected.length)
      parts.push(`Unexpected column${unexpected.length > 1 ? 's' : ''}: ${unexpected.join(', ')}`);
    cause = `${entity}.csv has a different header from the schema expected by the pipeline. ${parts.join(' · ')}`;
    const actions = [];
    if (missing.length) actions.push(`add ${missing.join(', ')}`);
    if (unexpected.length) actions.push(`remove ${unexpected.join(', ')}`);
    fix = `Update the CSV header: ${actions.join(' and ')}. Keep the exact configured column names, then retry.`;
  } else if (text.includes('Header-only or empty source')) {
    title = 'Source file contains no data rows';
    cause = `${entity}.csv is empty or contains only the header row, so there is nothing to load.`;
    fix =
      'Add at least one valid data row to the file, save it in the same RAW partition, then retry.';
  } else if (/not found|missing source/i.test(text)) {
    title = 'Required source file was not found';
    cause = `The pipeline could not find ${entity}.csv in the selected RAW load-date folder.`;
    fix = 'Upload the correctly named CSV file to the selected load-date partition, then retry.';
  } else if (/duplicate|primary key/i.test(text)) {
    title = 'Duplicate primary key detected';
    cause = `${entity}.csv contains more than one row with the same primary key.`;
    fix = 'Make each primary-key value unique, replace the source file, then retry.';
  } else if (/required|null|blank/i.test(text)) {
    title = 'Required data is missing';
    cause = `${entity}.csv contains a blank or invalid value in a required field.`;
    fix =
      'Complete the required value shown in the technical details, replace the file, then retry.';
  }

  return { title, cause, fix, technical: text };
}
function issueHtml(issue, compact = false) {
  const info = issueExplanation(issue);
  if (compact) return `<div class="issue-summary issue-compact"><b>${esc(info.title)}</b></div>`;
  return `<div class="issue-summary"><b>${esc(info.title)}</b><p>${esc(info.cause)}</p><small><strong>How to fix:</strong> ${esc(info.fix)}</small><details><summary>Technical details</summary><code>${esc(info.technical)}</code></details></div>`;
}
// Refresh lifecycle: one non-overlapping poll loop for the current page.
const AUTO_REFRESH_MS = 15000;
function refreshControlsHtml(showAuto = true) {
  return `<div class="refresh-controls">${showAuto ? `<span class="refresh-toggle-label">Auto-refresh</span><button type="button" class="switch ${state.autoRefresh ? 'on' : ''}" role="switch" aria-label="Auto-refresh" aria-checked="${state.autoRefresh}" data-auto-refresh onclick="setAutoRefresh(!state.autoRefresh)"></button>` : ''}<span class="refresh-state" data-refresh-state role="status" aria-live="polite"></span><button type="button" class="action" data-refresh-button onclick="refreshCurrentPage(true)">↻ Refresh</button></div>`;
}
function updateRefreshControls() {
  document.querySelectorAll('[data-auto-refresh]').forEach((button) => {
    button.classList.toggle('on', state.autoRefresh);
    button.setAttribute('aria-checked', String(state.autoRefresh));
  });
  document.querySelectorAll('[data-refresh-state]').forEach((element) => {
    const last = state.lastRefreshed[state.currentPage];
    element.textContent = state.refreshBusy
      ? 'Updating…'
      : state.refreshError
        ? 'Update failed · retrying is available'
        : `${state.currentPage === 'monitoring' ? 'Manual refresh' : state.autoRefresh ? `Every ${AUTO_REFRESH_MS / 1000}s` : 'Paused'}${last ? ` · Updated ${new Date(last).toLocaleTimeString('en-GB', { timeZone: 'Asia/Bangkok' })}` : ''}`;
    element.classList.toggle('danger', Boolean(state.refreshError));
    element.title = state.refreshError;
  });
  document.querySelectorAll('[data-refresh-button]').forEach((button) => {
    button.disabled = state.refreshBusy;
  });
}
// Display label only: intended run frequency. Every DAG is still started manually in the MVP.
function dagFrequency(dagId) {
  return dagId === 'wph_pet_model_score' ? 'Monthly' : 'Daily';
}
function scheduleAutoRefresh() {
  if (state.refreshTimer) window.clearTimeout(state.refreshTimer);
  state.refreshTimer = null;
  if (state.autoRefresh && ['dags', 'detail'].includes(state.currentPage)) {
    state.refreshTimer = window.setTimeout(() => refreshCurrentPage(), AUTO_REFRESH_MS);
  }
}
function setAutoRefresh(enabled) {
  state.autoRefresh = enabled;
  updateRefreshControls();
  if (enabled) refreshCurrentPage();
  else scheduleAutoRefresh();
}
async function refreshCurrentPage(manual = false) {
  if (state.refreshBusy || !['dags', 'detail', 'monitoring'].includes(state.currentPage)) return;
  const page = state.currentPage;
  const version = state.viewVersion;
  state.refreshBusy = true;
  updateRefreshControls();
  try {
    if (page === 'dags') await loadDags();
    else if (page === 'monitoring') await loadMonitoring();
    else await refreshActiveDag();
    if (page === state.currentPage && version === state.viewVersion) {
      state.refreshError = '';
      state.lastRefreshed[page] = Date.now();
    }
  } catch (error) {
    if (page === state.currentPage && version === state.viewVersion) {
      state.refreshError = error.message;
      if (manual) toast(`Could not update status: ${error.message}`, true);
    }
  } finally {
    state.refreshBusy = false;
    updateRefreshControls();
    scheduleAutoRefresh();
  }
}
function showPage(page) {
  if ($('monitorTaskDialog')?.open) closeMonitorTasks();
  state.currentPage = page;
  state.viewVersion += 1;
  state.refreshError = '';
  if (state.refreshTimer) window.clearTimeout(state.refreshTimer);
  state.refreshTimer = null;
  document.querySelectorAll('.page').forEach((element) => element.classList.remove('active'));
  $(`page-${page}`).classList.add('active');
  document
    .querySelectorAll('.nav')
    .forEach((element) => element.classList.toggle('active', element.dataset.page === page));
  if (page === 'dags' || page === 'monitoring') refreshCurrentPage(true);
  if (page === 'runs') loadRuns();
  if (page === 'sql') loadSQLCatalog();
  if (page === 'observability') loadObservability();
  if (page === 'settings' && typeof loadSettings === 'function') loadSettings();
  if (page === 'monitoring' && $('monitorDataQuality')?.open) loadDataQuality();
  if (page === 'monitoring' && typeof loadSla === 'function') loadSla(); // manual SLA check on opening Monitoring
  updateRefreshControls();
  scheduleAutoRefresh();
}
document.querySelectorAll('.nav').forEach((button) => {
  if (button.dataset.page) button.onclick = () => showPage(button.dataset.page);
});

function dagStageLabel(id) {
  return ({wph_raw_to_stg: 'RAW → STG', wph_stg_to_sqlite: 'STG → SQLite', wph_stg_to_postgres: 'STG → PostgreSQL', wph_dwh_to_crm: 'DWH → CRM (historical)', wph_crm_daily_ops: 'CRM daily operations', wph_pet_model_score: 'Pet model scoring'})[id] || id;
}
function dagStageColor(id) {
  return ({wph_raw_to_stg: '#168f84', wph_stg_to_sqlite: '#6489cc', wph_stg_to_postgres: '#b27824', wph_dwh_to_crm: '#8964bb', wph_crm_daily_ops: '#8964bb', wph_pet_model_score: '#4168a5'})[id] || '#6489cc';
}

// DAG list and enable/run actions.
async function loadDags() {
  state.dags = await api('/api/dags');
  renderDags();
}
function renderDags() {
  const search = $('dagSearch').value.toLowerCase();
  const tag = $('tagFilter').value.toLowerCase();
  // Retired launch tile only: keep the registry and history available for fallback/audit.
  const visibleDags = state.dags.filter((dag) => dag.dag_id !== 'wph_stg_to_sqlite');
  const filtered = visibleDags.filter((dag) => {
    const matchesState =
      state.dagFilter === 'all' || (state.dagFilter === 'active' ? dag.enabled : !dag.enabled);
    return (
      matchesState &&
      (!search ||
        dag.dag_id.toLowerCase().includes(search) ||
        dag.description.toLowerCase().includes(search)) &&
      (!tag || dag.tags.some((item) => item.toLowerCase().includes(tag)))
    );
  });
  $('countAll').textContent = visibleDags.length;
  $('dagRows').innerHTML =
    filtered
      .map(
        (dag) => `
    <tr>
      <td><button aria-label="${dag.enabled ? 'Pause' : 'Enable'} ${esc(dag.dag_id)}" class="switch ${dag.enabled ? 'on' : ''}" onclick="toggleDag('${dag.dag_id}',${!dag.enabled})"></button></td>
      <td><div class="dag-name" onclick="openDag('${dag.dag_id}')">${esc(dag.dag_id)}</div><div class="tags">${dag.tags.map((item) => `<span class="tag">${esc(item)}</span>`).join('')}</div></td>
      <td>${dag.owner ?? (dag.dag_id === 'wph_dwh_to_crm' ? 'ds-core' : 'dp-core')}</td><td>${dag.recent.length}</td><td><span class="tag">${dagFrequency(dag.dag_id)}</span></td>
      <td>${dag.last_run ? `${statusBadge(dag.last_run.status)}<br><small>${fmtDate(dag.last_run.started_at)}</small>` : '—'}</td>
      <td><div class="dot-row">${dag.recent.map((status) => `<i title="${status}" class="run-dot ${status}"></i>`).join('')}</div></td>
      <td class="actions"><button class="action" title="${dag.dag_id === 'wph_full_pipeline' ? 'Choose load date and run pipeline' : 'Run T-1'}" onclick="quickRun('${dag.dag_id}')">▶</button><button class="action" onclick="openDag('${dag.dag_id}')">View</button></td>
    </tr>`,
      )
      .join('') || '<tr><td colspan="8" class="empty">No DAG matches the filter.</td></tr>';
}
async function toggleDag(id, enabled) {
  await api(`/api/dags/${id}?enabled=${enabled}`, { method: 'PATCH' });
  await loadDags();
}
async function quickRun(id) {
  if (id === 'wph_full_pipeline') {
    await openDag(id);
    $('detailDate')?.focus();
    return;
  }
  try {
    await api(`/api/dags/${id}/runs`, {
      method: 'POST',
      body: JSON.stringify({ load_date: bangkokDate(-1) }),
    });
    toast(`${id} queued for ${bangkokDate(-1)}`);
    window.setTimeout(loadDags, 900);
  } catch (error) {
    toast(error.message, true);
  }
}
$('dagSearch').oninput = renderDags;
$('tagFilter').oninput = renderDags;
document.querySelectorAll('[data-dag-filter]').forEach((button) => {
  button.onclick = () => {
    state.dagFilter = button.dataset.dagFilter;
    document
      .querySelectorAll('[data-dag-filter]')
      .forEach((item) => item.classList.toggle('selected', item === button));
    renderDags();
  };
});

// DAG detail: run matrix, task inspection and read-only source.
async function openDag(id, runId = null, taskId = null) {
  state.activeDag =
    state.dags.find((dag) => dag.dag_id === id) ||
    (await api('/api/dags')).find((dag) => dag.dag_id === id);
  state.detailHistory = await api(`/api/dags/${id}/history?limit=${state.detailHistoryLimit}`);
  state.activeRun = runId
    ? state.detailHistory.find((run) => run.run_id === runId) || (await api(`/api/runs/${runId}`))
    : state.detailHistory[0] || null;
  state.activeTask =
    state.activeRun?.tasks?.find((task) => task.task_id === taskId) ||
    state.activeRun?.tasks?.[0] ||
    null;
  state.detailTab = 'grid';
  state.inspectorTab = 'details';
  showPage('detail');
  state.lastRefreshed.detail = Date.now();
  renderDetail();
}
async function refreshActiveDag() {
  const dagId = state.activeDag?.dag_id;
  const version = state.viewVersion;
  if (!dagId) return;
  const runId = state.activeRun?.run_id;
  const previousStatus = state.activeRun?.status;
  const history = await api(`/api/dags/${dagId}/history?limit=${state.detailHistoryLimit}`);
  // Ignore an old response if the user navigated or selected another run while it was in flight.
  if (
    state.currentPage !== 'detail' ||
    state.viewVersion !== version ||
    state.activeDag?.dag_id !== dagId ||
    state.activeRun?.run_id !== runId
  )
    return;
  const taskId = state.activeTask?.task_id;
  state.detailHistory = history;
  state.activeRun =
    history.find((run) => run.run_id === runId) || state.activeRun || history[0] || null;
  state.activeTask =
    state.activeRun?.tasks?.find((task) => task.task_id === taskId) ||
    state.activeRun?.tasks?.[0] ||
    null;
  updateDetailRunStatus();
  if (['QUEUED', 'RUNNING'].includes(previousStatus) && state.activeRun?.status === 'FAILED') {
    state.activeTask =
      state.activeRun.tasks.find((task) => task.status === 'FAILED') ||
      state.activeRun.tasks.find((task) => task.status === 'BLOCKED') ||
      state.activeTask;
    state.inspectorTab = 'logs';
    toast(`Run failed at ${state.activeTask?.task_id || 'runner'} — open error log`, true);
  }
  if (state.detailTab === 'grid') renderRunExplorer();
  if (
    ['QUEUED', 'RUNNING'].includes(previousStatus) &&
    !['QUEUED', 'RUNNING'].includes(state.activeRun?.status)
  ) {
    await loadDags();
  }
}
function renderDetail() {
  const dag = state.activeDag;
  $('dagDetail').innerHTML = `
    <div class="detail-header">
      <div><h2>${esc(dag.dag_id)}</h2><p>${esc(dag.description)}</p></div>
      <div class="run-controls"><div id="detailRunStatus" class="detail-run-status" aria-live="polite">${detailRunStatusHtml()}</div><label>Load date<input id="detailDate" type="date" value="${state.activeRun?.load_date || bangkokDate(-1)}"></label>${typeof modeChipHtml === 'function' ? modeChipHtml(dag.dag_id) : ''}<button class="primary" onclick="runCurrentDag()">▶ Run DAG</button></div>
    </div>
    <div class="detail-view-toolbar"><div class="tabs detail-tabs"><button class="${state.detailTab === 'grid' ? 'active' : ''}" onclick="setDetailTab('grid')">Grid & Runs</button><button class="${state.detailTab === 'code' ? 'active' : ''}" onclick="setDetailTab('code')">Code</button></div>${refreshControlsHtml()}</div>
    <div id="detailBody"></div>`;
  renderDetailBody();
  updateRefreshControls();
}
function setDetailTab(tab) {
  state.detailTab = tab;
  renderDetail();
}
function renderDetailBody() {
  if (state.detailTab === 'graph') {
    $('detailBody').innerHTML = buildGraph(state.activeRun?.tasks || []);
    return;
  }
  if (state.detailTab === 'code') {
    loadCode();
    return;
  }
  renderRunExplorer();
}
async function setDetailHistoryLimit(value) {
  state.detailHistoryLimit = [10, 25, 50].includes(Number(value)) ? Number(value) : 10;
  await refreshActiveDag();
}
function detailRunStatusHtml() {
  return `<small>Run status</small>${statusBadge(state.activeRun?.status || 'NOT_RUN')}`;
}
function updateDetailRunStatus() {
  const element = $('detailRunStatus');
  if (element) element.innerHTML = detailRunStatusHtml();
}
// RAW → STG retry clarity (display only). A RUNNING task whose checksum step found unchanged input is only being
// re-checked: it will be SKIPPED without validating or writing STG again.
function taskIsCheckOnly(task) {
  return task?.status === 'RUNNING' && (task.phase === 'PREFLIGHT' || (task.events || []).some(
    (event) => event.phase === 'CHECKSUM' && event.status === 'SUCCESS' && event.metadata?.unchanged === true));
}
function retryButtonLabel(run) {
  const tasks = run?.tasks || [];
  const failed = tasks.filter((task) => task.status === 'FAILED').length;
  const blocked = tasks.filter((task) => task.status === 'BLOCKED').length;
  if (!failed && !blocked) return { text: 'Retry failed', title: 'No failed or blocked task in the selected run.' };
  if (!blocked) return { text: `Retry ${failed} failed`, title: 'Re-runs only the failed tasks of the selected run.' };
  return run.dag_id === 'wph_raw_to_stg'
    ? { text: `Retry ${failed} failed · re-check ${blocked} blocked`,
        title: 'Blocked files were never written in that run, so they are re-checked. Files whose checksum is unchanged are skipped without rewriting STG.' }
    : { text: `Retry ${failed} failed + ${blocked} blocked`, title: 'Blocked tasks did not run because an upstream task failed.' };
}
function rawRetrySummaryHtml(run) {
  if (run?.dag_id !== 'wph_raw_to_stg' || ['QUEUED', 'RUNNING'].includes(run.status) || !run.tasks?.length) return '';
  const count = (status) => run.tasks.filter((task) => task.status === status).length;
  const parts = [['Reprocessed', count('SUCCESS')], ['Unchanged (skipped)', count('SKIPPED')], ['Failed', count('FAILED')], ['Blocked', count('BLOCKED')]]
    .filter(([, n]) => n > 0).map(([label, n]) => `${label} <b>${n}</b>`);
  return `<p class="run-duration-summary raw-retry-summary">${parts.join(' · ')}${run.parent_run_id ? ' · Retry of an earlier run' : ''}</p>`;
}
function runSummaryHtml(run) {
  if (!run || ['QUEUED', 'RUNNING'].includes(run.status)) return '';
  const countsKnown =
    run.status === 'SUCCESS' ||
    [run.source_rows, run.loaded_rows, run.rejected_rows].some(
      (value) => Number.isFinite(value) && value > 0,
    );
  const cumulative = run.dag_id === 'wph_stg_to_sqlite' && run.tasks?.some(
    (task) => (task.events || []).some((event) => event.phase === 'BUILD_CURRENT'),
  );
  const cards = countsKnown
    ? [
        [['wph_dwh_to_crm', 'wph_pet_model_score'].includes(run.dag_id) ? 'Eligible Pets to score' : cumulative ? 'Historical input observations' : 'Source rows', run.source_rows],
        [run.dag_id === 'wph_dwh_to_crm' ? 'Verified scored Pets' : cumulative ? 'Verified current rows' : 'Loaded rows', run.loaded_rows],
        ['Rejected rows', run.rejected_rows],
      ].filter(([, value]) => Number.isFinite(value) && value >= 0)
    : [];
  const timed = Number.isFinite(run.duration_ms) && run.duration_ms >= 0;
  if (!cards.length)
    return timed
      ? `<p class="run-duration-summary">Duration: <b>${duration(run.duration_ms)}</b> · Row counts were not confirmed.</p>`
      : '';
  if (timed) cards.push(['Duration', duration(run.duration_ms)]);
  const note = cumulative
    ? 'Totals span multiple tables, not unique business records. Historical inputs include repeated snapshots; current is deduplicated by business key. Compare expected and actual rows in each task’s RECONCILE_SQLITE / RECONCILE_CURRENT log. Historical runs retain their original destination.'
    : 'Totals span multiple tables, not unique business records. dim_date keeps distinct dates; compare expected and actual rows in each task’s reconciliation log.';
  const backup = run.metadata?.warehouse_backup;
  const backupUrl = backup?.status === 'VERIFIED' && /^https:\/\/drive\.google\.com\//.test(backup.file_url || '') ? backup.file_url : null;
  const backupHtml = backupUrl
    ? `<p class="muted">Drive DWH verified · As of ${esc(backup.as_of_date)} · <a href="${esc(backupUrl)}" target="_blank" rel="noopener noreferrer">Download warehouse.db ↗</a></p>`
    : backup?.status === 'SKIPPED_INCOMPLETE' ? `<p class="muted">Drive DWH not updated: ${esc(backup.reason)}</p>` : '';
  return `<div class="metrics run-summary">${cards.map(([label, value]) => `<div class="metric"><small>${label}</small><strong>${value}</strong></div>`).join('')}</div>${run.dag_id === 'wph_stg_to_sqlite' ? `<p class="muted">${note}</p>${backupHtml}` : ''}`;
}
// Run column header: horizontal "26 Nov" / "22:23" (Asia/Bangkok); full timestamp, load date and run ID in the tooltip.
function runHeadingParts(iso) {
  if (!iso) return { day: '—', time: '' };
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Bangkok', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false })
    .formatToParts(new Date(iso)).map((part) => [part.type, part.value]));
  return { day: `${parts.day} ${parts.month}`, time: `${parts.hour}:${parts.minute}` };
}
function runHeadingHtml(item) {
  const { day, time } = runHeadingParts(item.started_at);
  const tip = `Executed ${fmtDate(item.started_at)} (Asia/Bangkok)\nLoad date ${item.load_date}\nRun ID ${item.run_id}`;
  const active = state.activeRun?.run_id === item.run_id;
  return `<th class="run-heading${active ? ' active' : ''}" scope="col"><button title="${esc(tip)}" aria-label="${esc(tip.replace(/\n/g, ' · '))}" onclick="selectRun('${item.run_id}')"><span>${esc(day)}</span><small>${esc(time)}</small></button></th>`;
}
// CRM Daily Ops: execution status (run) and publication status (active queue) are shown separately.
const CRM_PUBLICATION_CLASS = { PUBLISHED: 'published', UNCHANGED: 'unchanged', NOT_PUBLISHED_NEWER_ACTIVE: 'not-published', NOT_PUBLISHED_HISTORICAL_SNAPSHOT: 'not-published' };
function crmPublicationHtml(run) {
  const pub = run?.metadata?.crm_publication;
  if (!pub || ['QUEUED', 'RUNNING'].includes(run.status)) return '';
  return `<div class="crm-publication ${CRM_PUBLICATION_CLASS[pub.publication_status] || ''}"><span><small>Execution</small><b>${esc(run.status)}</b></span>
    <span><small>Publication</small><b>${esc(pub.publication)}</b></span>
    <span><small>Active CRM queue</small><b>${esc(pub.active_queue_as_of_date || '—')}</b></span>
    <span><small>Result saved</small><b>${pub.active_snapshot === false ? 'Historical snapshot result' : 'Historical result for this load date'}</b></span></div>`;
}
function crmPublicationNote(run) {
  const pub = run?.metadata?.crm_publication;
  return pub && String(pub.publication_status).startsWith('NOT_PUBLISHED') ? '<small class="pub-note">Not published · newer active queue preserved</small>' : '';
}
// Task Details: the processing mode RECORDED on the selected run (captured when it was queued), never the current
// Settings value. Older runs and DAGs outside the setting have none.
const MODE_DAG_IDS = ['wph_full_pipeline', 'wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops'];
function runProcessingMode(run) {
  const mode = run?.metadata?.processing_mode;
  if (mode === 'FORCE_REPROCESS') return 'Force Reprocess';
  if (mode === 'INCREMENTAL') return 'Incremental Processing';
  return MODE_DAG_IDS.includes(run?.dag_id) ? 'Not recorded (run predates Processing Mode)' : 'Not applicable';
}
function renderRunExplorer() {
  updateDetailRunStatus();
  const checkedTasks = [...document.querySelectorAll('[data-task]:checked')].map(
    (input) => input.dataset.task,
  );
  const oldScroll = document.querySelector('.matrix-scroll');
  const scrollPosition = { top: oldScroll?.scrollTop || 0, left: oldScroll?.scrollLeft || 0 };
  const dag = state.activeDag;
  const run = state.activeRun;
  const runColumns = state.detailHistory.slice(0, state.detailHistoryLimit).reverse();
  const failedTask =
    run?.tasks?.find((task) => task.status === 'FAILED') ||
    run?.tasks?.find((task) => task.status === 'BLOCKED');
  const runAlert =
    run?.status === 'FAILED' && failedTask
      ? `<div class="log-box error-log run-alert"><div><b>Run failed at ${esc(failedTask.task_id)}</b><p>${esc(failedTask.message || 'Open the task log for details.')}</p></div><button class="action" onclick="selectTaskInstance('${run.run_id}','${esc(failedTask.task_id)}')">View error log</button></div>`
      : ['QUEUED', 'RUNNING'].includes(run?.status)
        ? `<div class="log-box progress-alert"><b>${run.status === 'QUEUED' ? 'Waiting for worker' : 'Run in progress'}</b><p>Task states come from the server. Use the Auto-refresh switch above for live updates, or click Refresh.</p></div>`
        : '';
  const retry = retryButtonLabel(run);
  $('detailBody').innerHTML = `
    ${runSummaryHtml(run)}
    ${typeof runModeHtml === 'function' ? runModeHtml(run) : ''}
    ${crmPublicationHtml(run)}
    ${rawRetrySummaryHtml(run)}
    ${runAlert}
    ${typeof resumePanelHtml === 'function' ? resumePanelHtml(run) : ''}
    <div class="panel explorer-layout">
      <section class="run-matrix"><div class="panel-heading"><div><h3>Task × Run history</h3><p>${runColumns.length} runs shown · Oldest → newest · All load dates · Times in Asia/Bangkok · Scroll horizontally for more.</p></div><div class="matrix-history-actions"><label>History<select aria-label="Grid history limit" onchange="setDetailHistoryLimit(this.value)">${[10, 25, 50].map((n) => `<option ${n === state.detailHistoryLimit ? 'selected' : ''} value="${n}">Last ${n} runs</option>`).join('')}</select></label>${state.activeDag.dag_id === 'wph_full_pipeline' ? '' : `<button class="action" onclick="runSelected()">Run selected</button><button class="action" title="${esc(retry.title)}" onclick="retryFailed()">${esc(retry.text)}</button>`}</div></div>
        <div class="matrix-legend" aria-label="Task status legend"><span><i class="legend-cell QUEUED"></i>Queued</span><span><i class="legend-cell RUNNING"></i>Running</span>${dag.dag_id === 'wph_raw_to_stg' ? '<span><i class="legend-cell RUNNING checking"></i>Checking (unchanged)</span>' : ''}<span><i class="legend-cell SUCCESS"></i>Success</span><span><i class="legend-cell FAILED"></i>Failed</span><span><i class="legend-cell BLOCKED"></i>Blocked</span><span><i class="legend-cell SKIPPED"></i>Skipped</span></div>
        <div class="matrix-scroll"><table class="history-matrix" style="width:${220 + runColumns.length * 72}px"><colgroup><col class="task-column">${runColumns.map(() => '<col class="run-column">').join('')}</colgroup><thead><tr><th>Entity task</th>${runColumns.map((item) => runHeadingHtml(item)).join('')}</tr></thead><tbody>${dag.tasks
          .map(
            (taskId) =>
              `<tr><td><label>${state.activeDag.dag_id === 'wph_full_pipeline' ? '' : `<input type="checkbox" data-task="${esc(taskId)}">`}<b>${esc(taskId)}</b></label></td>${runColumns
                .map((item) => {
                  const task = item.tasks.find((value) => value.task_id === taskId);
                  const selected =
                    state.activeRun?.run_id === item.run_id && state.activeTask?.task_id === taskId;
                  const checking = taskIsCheckOnly(task);
                  const label = checking
                    ? `${taskId} · Checking · ${task.phase === 'PREFLIGHT' ? 'reading source and checksum' : 'checksum unchanged — will be skipped, no STG write'} · ${fmtDate(item.started_at)}`
                    : `${taskId} · ${task?.status || 'Not run'}${task?.phase ? ` · ${task.phase}` : ''} · ${fmtDate(item.started_at)} · ${duration(task?.duration_ms)}`;
                  return `<td><button title="${esc(label)}" aria-label="${esc(label)}" aria-pressed="${selected}" class="task-cell ${task?.status || 'NOT_RUN'}${checking ? ' checking' : ''} ${selected ? 'selected' : ''}" style="animation-delay:-${Date.now() % 1800}ms" onclick="selectTaskInstance('${item.run_id}','${esc(taskId)}')"></button></td>`;
                })
                .join('')}</tr>`,
          )
          .join('')}</tbody></table></div>
      </section>
      <section class="task-inspector">${taskInspector(state.activeTask, run)}</section>
    </div>`;
  document.querySelectorAll('[data-task]').forEach((input) => {
    input.checked = checkedTasks.includes(input.dataset.task);
  });
  const newScroll = document.querySelector('.matrix-scroll');
  if (newScroll) {
    newScroll.scrollTop = scrollPosition.top;
    newScroll.scrollLeft = scrollPosition.left;
  }
}
function taskStepLog(task) {
  const events = task.events || [];
  return `<div class="task-step-log"><h4>Step log · ${events.length} events</h4>${
    events.length
      ? `<table><thead><tr><th>Time (Bangkok)</th><th>Step</th><th>State</th><th>Duration</th><th>Counts / result</th></tr></thead><tbody>${events
          .map(
            (event) =>
              `<tr><td>${fmtDate(event.occurred_at)}</td><td>${esc(event.phase)}</td><td>${esc(event.status)}</td><td>${event.duration_ms == null ? 'N/A' : duration(event.duration_ms)}</td><td>${esc(
                Object.entries(event.metadata || {})
                  .map(([key, value]) => key + ': ' + (value && typeof value === 'object' ? JSON.stringify(value) : value))
                  .join(' · ') ||
                  event.message ||
                  '—',
              )}</td></tr>`,
          )
          .join('')}</tbody></table>`
      : '<p>No step events were recorded for this older attempt. Its summary is retained below; missing timing is N/A.</p>'
  }</div>`;
}
function inspectorDurationChart(history) {
  const attempts = history.map(({ run, task }) => ({
    ...task,
    dag_id: run.dag_id,
    run_id: run.run_id,
    run_started_at: run.started_at,
    load_date: run.load_date,
  }));
  const taskId = attempts[0]?.task_id;
  return allTaskDurationLines(attempts, taskId ? [taskId] : [], false, { singleTask: true });
}
function taskInspector(task, run) {
  if (!task)
    return '<div class="empty-state"><h3>Select a task instance</h3><p>Choose a status cell to view counts, paths, logs and duration.</p></div>';
  const taskHistory = state.detailHistory
    .map((item) => ({
      run: item,
      task: item.tasks.find((value) => value.task_id === task.task_id),
    }))
    .filter((item) => item.task);
  const tabs = ['details', 'logs', 'duration'];
  const taskAction = run?.dag_id === 'wph_full_pipeline'
    ? (task.target_path ? `<button class="primary" onclick="openDag('${esc(task.task_id)}','${esc(task.target_path)}')">Open child run →</button>` : '')
    : `<button class="primary" onclick="retryTask('${run.run_id}','${esc(task.task_id)}')">↻ Re-run this task</button>`;
  const failed = ['FAILED', 'BLOCKED'].includes(task.status);
  const result = failed
    ? issueHtml(task)
    : `<div class="task-log-result"><b>${task.status === 'SUCCESS' ? 'Task completed' : task.status === 'SKIPPED' ? 'Task unchanged' : 'Task in progress'}</b><p>${esc(task.message || 'No result recorded yet.')}</p></div>`;
  return `<div class="inspector-title"><div><h3>${esc(task.task_id)}</h3><p>${esc(run?.run_id || '')} · Attempt ${task.attempt || 1}</p></div>${statusBadge(task.status)}</div>
    <div class="tabs inspector-tabs">${tabs.map((tab) => `<button class="${state.inspectorTab === tab ? 'active' : ''}" onclick="setInspectorTab('${tab}')">${tab[0].toUpperCase() + tab.slice(1)}</button>`).join('')}</div>
    ${state.inspectorTab === 'details' ? `<div class="metrics compact"><div class="metric"><small>Source</small><strong>${task.source_rows || 0}</strong></div><div class="metric"><small>Loaded</small><strong>${task.loaded_rows || 0}</strong></div><div class="metric"><small>Rejected</small><strong>${task.rejected_rows || 0}</strong></div><div class="metric"><small>Duration</small><strong>${duration(task.duration_ms)}</strong></div></div><dl class="detail-list"><dt>Executed</dt><dd>${fmtDate(task.started_at)}</dd><dt>Load date</dt><dd>${esc(run?.load_date || '—')}</dd><dt>Processing mode</dt><dd>${esc(runProcessingMode(run))}</dd><dt>Source path</dt><dd><code>${esc(task.source_path || '—')}</code></dd><dt>Target path</dt><dd><code>${esc(task.target_path || '—')}</code></dd>${taskLoadCondition(run?.dag_id, task) || `<dt>Checksum</dt><dd><code>${esc(task.checksum || '—')}</code></dd><dt>Message</dt><dd>${esc(task.message || '—')}</dd>`}</dl>${taskAction}` : ''}
    ${state.inspectorTab === 'logs' ? `<div class="log-box ${failed ? 'error-log' : 'normal-log'}">${taskStepLog(task)}${result}${taskChecksumLog(run?.dag_id, task)}${task.stack_trace ? `<details class="stack-details"><summary>Stack trace</summary><pre>${esc(task.stack_trace)}</pre></details>` : ''}</div>${taskAction}` : ''}
    ${state.inspectorTab === 'duration' ? inspectorDurationChart(taskHistory) : ''}`;
}
const taskLoadRules = {
  "wph_raw_to_stg": [
    "Load new or changed files after validation.",
    "Skip unchanged files with verified STG output.",
    "Retry failed or missing files (legacy retries may also recheck blocked files)."
  ],
  "wph_stg_to_postgres": [
    "Require all 18 STG files to be verified.",
    "Upsert incrementally by business key; skip unchanged or older records per load rules.",
    "Commit the full 9-table load atomically."
  ],
  "wph_crm_daily_ops": [
    "Require verified DWH data and an active scoring snapshot.",
    "Refresh the CRM queue based on new completed visits.",
    "Preserve existing risk scores, priorities and staff reviews."
  ]
};
function taskLoadCondition(dagId, task) {
  const rules = taskLoadRules[dagId];
  if (!Array.isArray(rules)) return '';
  const completed = task.status === 'SUCCESS' || task.status === 'SKIPPED';
  const committed = completed && dagId === 'wph_stg_to_postgres' && task.phase === 'COMMITTED_POSTGRES';
  const loadedLabel = committed ? 'Rows upserted' : dagId === 'wph_raw_to_stg' && task.status === 'SKIPPED' ? 'Previously loaded rows' : 'Loaded rows';
  const counts = [['Source rows', task.source_rows], [loadedLabel, task.loaded_rows], ['Rejected rows', task.rejected_rows]]
    .filter(([, value]) => Number.isFinite(value) && (completed || value > 0));
  const checks = [['CHECK_SCHEMA', 'Schema'], ['VERIFY_STG', 'STG output'], ['RECONCILE', 'Row reconciliation']]
    .map(([phase, label]) => [label, (task.events || []).filter((event) => event.phase === phase).at(-1)?.status])
    .filter(([, status]) => ['SUCCESS', 'FAILED'].includes(status));
  const summary = (items) => items.map(([label, value]) => `${esc(label)}: ${esc(value)}`).join(' · ');
  return `<dt>Load Conditions</dt><dd><ul class="task-load-rules">${rules.map((rule) => `<li>${esc(rule)}</li>`).join('')}</ul></dd>
    <dt>Execution Result</dt><dd>${statusBadge(task.status || 'NOT_RUN')}
    ${task.message ? `<div>${esc(task.message)}</div>` : ''}
    ${counts.length ? `<div>${summary(counts)}</div>` : ''}
    ${checks.length ? `<div>${summary(checks)}</div>` : ''}</dd>`;
}
function taskChecksumLog(dagId, task) {
  return task.checksum && Array.isArray(taskLoadRules[dagId])
    ? `<details><summary>Checksum (technical)</summary><code>${esc(task.checksum)}</code></details>`
    : '';
}
function setInspectorTab(tab) {
  state.inspectorTab = tab;
  renderRunExplorer();
}
function selectRun(runId) {
  state.activeRun = state.detailHistory.find((run) => run.run_id === runId);
  state.activeTask = state.activeRun?.tasks?.[0] || null;
  state.inspectorTab = 'details';
  renderRunExplorer();
}
function selectTaskInstance(runId, taskId) {
  state.activeRun = state.detailHistory.find((run) => run.run_id === runId);
  state.activeTask = state.activeRun?.tasks?.find((task) => task.task_id === taskId) || null;
  state.inspectorTab = ['FAILED', 'BLOCKED'].includes(state.activeTask?.status)
    ? 'logs'
    : 'details';
  renderRunExplorer();
}

function buildGraph(tasks) {
  const taskStatus = (taskId) => tasks.find((task) => task.task_id === taskId)?.status || 'NOT_RUN';
  return `<div class="panel pipeline-canvas"><div class="pipeline-row"><div class="node SUCCESS"><b>Start</b><small>Manual · ${esc(state.activeRun?.load_date || bangkokDate(-1))}</small></div><span class="connector">→</span><div class="node SUCCESS"><b>Preflight</b><small>Partition · files · non-empty · schema</small></div><span class="connector">→</span><div class="task-fanout">${state.activeDag.tasks.map((taskId) => `<button class="node ${taskStatus(taskId)}" onclick="openGraphTask('${esc(taskId)}')"><b>${esc(taskId)}</b><small>${taskStatus(taskId)}</small></button>`).join('')}</div><span class="connector">→</span><div class="node ${state.activeRun?.reconciliation_status === 'FAILED' ? 'FAILED' : 'SUCCESS'}"><b>Reconciliation</b><small>source = loaded + rejected</small></div><span class="connector">→</span><div class="node ${state.activeRun?.status || 'NOT_RUN'}"><b>Run log</b><small>Counts · duration · status</small></div></div><p class="graph-help">Task nodes are clickable. Select one to return to its run details.</p></div>`;
}
function openGraphTask(taskId) {
  state.activeTask = state.activeRun?.tasks?.find((task) => task.task_id === taskId) || null;
  state.detailTab = 'grid';
  state.inspectorTab = state.activeTask?.status === 'FAILED' ? 'logs' : 'details';
  renderDetail();
}
function codeViewHtml(data) {
  const highlighted =
    typeof Prism !== 'undefined' && Prism.languages.python
      ? Prism.highlight(data.code, Prism.languages.python, 'python')
      : esc(data.code);
  const lineNumbers = data.code
    .split('\n')
    .map((_, index) => index + 1)
    .join('\n');
  return `<div class="source-view"><div class="code-toolbar"><div><b>Read-only DAG source</b><span>${esc(data.path)}</span></div><div class="source-actions"><span class="source-language">Python</span><button class="action" onclick="copySourceCode()">Copy code</button></div></div><div class="code-editor" tabindex="0" role="region" aria-label="Python source code"><div class="source-line-numbers" aria-hidden="true">${lineNumbers}</div><pre><code id="sourceCode" class="language-python">${highlighted}</code></pre></div></div>`;
}
async function copySourceCode() {
  try {
    await navigator.clipboard.writeText($('sourceCode').textContent);
    toast('Code copied');
  } catch (error) {
    toast('Could not copy code. Select the source and copy manually.', true);
  }
}
async function loadCode() {
  const dagId = state.activeDag.dag_id;
  try {
    const data = await api(`/api/dags/${dagId}/code`);
    if (
      state.currentPage !== 'detail' ||
      state.activeDag?.dag_id !== dagId ||
      state.detailTab !== 'code'
    )
      return;
    $('detailBody').innerHTML = codeViewHtml(data);
  } catch (error) {
    if (
      state.currentPage === 'detail' &&
      state.activeDag?.dag_id === dagId &&
      state.detailTab === 'code'
    ) {
      $('detailBody').innerHTML =
        `<div class="log-box error-log">Could not load source code: ${esc(error.message)}</div>`;
    }
  }
}

// Explicit run/retry actions; selecting a checkbox alone never starts a job.
async function runCurrentDag(selectedTasks = null, parentRunId = null) {
  const loadDate = $('detailDate')?.value || bangkokDate(-1);
  try {
    const queued = await api(`/api/dags/${state.activeDag.dag_id}/runs`, {
      method: 'POST',
      body: JSON.stringify({
        load_date: loadDate,
        selected_tasks: selectedTasks,
        parent_run_id: parentRunId,
      }),
    });
    toast(`${selectedTasks ? 'Selected task(s)' : state.activeDag.dag_id} queued`);
    await openDag(state.activeDag.dag_id, queued.run_id);
  } catch (error) {
    toast(error.message, true);
  }
}
function runSelected() {
  if (state.activeDag?.dag_id === 'wph_full_pipeline') return toast('Use Run DAG to run all three stages.', true);
  const selected = [...document.querySelectorAll('[data-task]:checked')].map(
    (input) => input.dataset.task,
  );
  if (!selected.length) return toast('Select at least one task', true);
  runCurrentDag(selected, state.activeRun?.run_id || null);
}
async function retryFailed() {
  if (!state.activeRun) return toast('No run selected', true);
  if (state.activeRun.dag_id === 'wph_full_pipeline') return toast('Open the failed child run to retry it separately.', true);
  try {
    await api(`/api/runs/${state.activeRun.run_id}/retry`, { method: 'POST' });
    toast(state.activeRun.dag_id === 'wph_raw_to_stg' ? 'Retry queued · unchanged files will be skipped' : 'Failed tasks queued for retry');
    window.setTimeout(() => openDag(state.activeDag.dag_id), 1100);
  } catch (error) {
    toast(error.message, true);
  }
}
async function retryTask(runId, taskId) {
  try {
    const queued = await api(`/api/runs/${runId}/tasks/${encodeURIComponent(taskId)}/retry`, {
      method: 'POST',
    });
    toast(`${taskId} queued for re-run`);
    await openDag(queued.dag_id, queued.run_id, taskId);
  } catch (error) {
    toast(error.message, true);
  }
}

// Historical runs and monitoring drill-down.
async function loadRuns() {
  state.runs = await api('/api/runs');
  $('runRows').innerHTML =
    state.runs
      .map(
        (run) =>
          `<tr onclick="openRun('${run.dag_id}','${run.run_id}')"><td><code>${esc(run.run_id)}</code></td><td>${esc(run.dag_id)}</td><td>${typeof runModeCell === 'function' ? runModeCell(run) : '—'}</td><td>${run.load_date}</td><td>${statusBadge(run.status)}${crmPublicationNote(run)}</td><td>${run.source_rows}</td><td>${run.loaded_rows}</td><td>${run.rejected_rows}</td><td>${duration(run.duration_ms)}</td><td>${fmtDate(run.started_at)}</td></tr>`,
      )
      .join('') || '<tr><td colspan="10" class="empty">No runs yet.</td></tr>';
}
async function openRun(dagId, runId) {
  await openDag(dagId, runId);
}
async function openAlertDetails(dagId, runId, taskId) {
  try {
    await openDag(dagId, runId, taskId);
    state.inspectorTab = 'logs';
    renderRunExplorer();
  } catch (error) {
    toast(error.message, true);
  }
}

async function loadMonitoring() {
  const query = new URLSearchParams();
  const dag = $('monitorDag').value;
  const from = $('monitorDateFrom').value;
  const to = $('monitorDateTo').value;
  if (from && to && from > to) {
    toast('From date must be on or before To date.', true);
    return;
  }
  const scope = state.monitorHistoryScope;
  const limit = state.monitorHistoryLimit;
  query.set('history_scope', scope);
  query.set('history_limit', limit);
  query.set('date_scope', 'range');
  if (dag) query.set('dag_id', dag);
  if (from) query.set('date_from', from);
  if (to) query.set('date_to', to);
  const [data, warehouse] = await Promise.all([
    api(`/api/monitoring?${query}`),
    api('/api/warehouse').catch(() => ({ error: 'DWH status could not be read. Click Refresh to retry.' })),
  ]);
  if (
    state.currentPage !== 'monitoring' ||
    $('monitorDag').value !== dag ||
    $('monitorDateFrom').value !== from ||
    $('monitorDateTo').value !== to ||
    state.monitorHistoryScope !== scope ||
    state.monitorHistoryLimit !== limit
  )
    return;
  data.warehouse = warehouse;
  state.monitorData = data;
  renderMonitoring(data);
}
function monitorDatesChanged() {
  state.monitorAlertPage = 0;
  // Both bounds apply to every chart and log; blank means an open bound.
  return refreshCurrentPage(true);
}
function monitorAllDates() {
  $('monitorDateFrom').value = '';
  $('monitorDateTo').value = '';
  return monitorDatesChanged();
}
async function monitorLatestDate() {
  const data = await api('/api/monitoring');
  const latest = data.available_load_dates?.[0];
  if (!latest) return toast('No recorded load dates yet.');
  $('monitorDateFrom').value = latest;
  $('monitorDateTo').value = latest;
  return monitorDatesChanged();
}
function monitorDateScope(data) {
  if (data.date_scope !== 'range') return data.selected_load_date || 'No data yet';
  if (data.date_from && data.date_to) return `${data.date_from} → ${data.date_to} (inclusive)`;
  if (data.date_from) return `From ${data.date_from} onwards`;
  if (data.date_to) return `Up to ${data.date_to} (inclusive)`;
  return 'All load dates';
}
function monitorClock(ms) {
  if (ms == null) return '—';
  const seconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes} min${seconds % 60 ? ` ${seconds % 60} sec` : ''}` : `${seconds} sec`;
}
function monitorTimeKpi(run, target) {
  if (!run) return '<span class="monitor-muted">Not timed yet</span>';
  if (run.status === 'QUEUED') return '<span class="monitor-muted">Waiting to start</span>';
  const active = run.status === 'RUNNING';
  const elapsed = active
    ? Math.max(0, Date.now() - new Date(run.started_at).getTime())
    : run.duration_ms;
  if (elapsed == null) return '<span class="monitor-muted">Duration unavailable</span>';
  const over = elapsed > target * 1000;
  return `<div class="monitor-timing"><b>${active ? 'Running · ' : ''}${monitorClock(elapsed)}</b><span class="monitor-time-tag ${over ? 'over' : 'within'}">${over ? `Over target by ${monitorClock(elapsed - target * 1000)}` : 'Within target'}</span></div>`;
}
const MONITOR_STAGES = [
  ['wph_raw_to_stg', 'RAW → STG'],
  ['wph_stg_to_postgres', 'STG → DWH'],
  ['wph_crm_daily_ops', 'CRM daily operations'],
];
function monitorRunDuration(run) {
  if (run.status === 'QUEUED') return 'Not started';
  if (run.status === 'RUNNING' && Number.isFinite(Date.parse(run.started_at)))
    return monitorClock(Math.max(0, Date.now() - Date.parse(run.started_at)));
  return run.duration_ms == null ? 'Not recorded' : monitorClock(run.duration_ms);
}
function monitorRunSummary(run) {
  if (run.status === 'QUEUED') return 'Waiting to start.';
  if (run.status === 'RUNNING') return 'Execution in progress.';
  const tasks = run.tasks || [];
  if (run.status === 'FAILED') {
    const failed = tasks.filter((task) => task.status === 'FAILED').length;
    const blocked = tasks.filter((task) => task.status === 'BLOCKED').length;
    return failed ? `${failed} failed${blocked ? ` · ${blocked} blocked` : ''}.` : 'Execution failed. Review the logs.';
  }
  if (tasks.length && tasks.every((task) => task.status === 'SKIPPED'))
    return 'Unchanged · Existing output reused.';
  if (run.status === 'SUCCESS' && run.dag_id === 'wph_raw_to_stg' && Number.isFinite(run.loaded_rows))
    return `${run.loaded_rows.toLocaleString('en-US')} rows in STG${run.rejected_rows ? ` · ${run.rejected_rows} rejected` : ''}.`;
  const passed = tasks.filter((task) => ['SUCCESS', 'SKIPPED'].includes(task.status)).length;
  return tasks.length ? `${passed} of ${tasks.length} tasks completed or unchanged.` : 'No task results recorded.';
}
function monitorRunButton(run, logs = false) {
  return `<button class="action" aria-haspopup="dialog" data-run-id="${esc(run.run_id)}" onclick="openMonitorRun(this.dataset.runId,${logs})">${logs ? 'Details &amp; logs' : 'View details'}</button>`;
}
function monitorRunCard(name, run) {
  return `<article class="panel monitor-run-card"><div class="monitor-run-top"><h3>${esc(name)}</h3>${statusBadge(run.status)}</div><dl class="run-facts"><div><dt>Requested load date</dt><dd>${esc(run.load_date)}</dd></div><div><dt>Started at · Bangkok</dt><dd>${run.status === 'QUEUED' ? '—' : fmtDate(run.started_at)}</dd></div><div><dt>Duration</dt><dd>${monitorRunDuration(run)}</dd></div></dl><p class="monitor-execution-summary">${esc(monitorRunSummary(run))}</p><div class="run-card-bottom">${monitorRunButton(run)}</div></article>`;
}
function monitorRunHistory(data) {
  const runs = data.runs || [];
  return `<section class="panel monitor-history"><div class="monitor-history-heading"><h3>Run History</h3><p>${runs.length} executions in this view · Newest first</p></div>${runs.length ? `<div class="table-panel monitor-history-scroll"><table><thead><tr><th>DAG</th><th>Status</th><th>Requested load date</th><th>Started at · Bangkok</th><th>Duration</th><th>Action</th></tr></thead><tbody>${runs.map((run) => `<tr><td>${esc(run.dag_id)}</td><td>${statusBadge(run.status)}</td><td>${esc(run.load_date)}</td><td>${run.status === 'QUEUED' ? '—' : fmtDate(run.started_at)}</td><td>${monitorRunDuration(run)}</td><td>${monitorRunButton(run, true)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="monitor-history-heading muted">No executions match the selected filters.</p>'}</section>`;
}
let monitorRunRequest = 0;
async function openMonitorRun(runId, showLogs = false) {
  const dialog = $('monitorRunDialog');
  const body = $('monitorRunDialogBody');
  const request = ++monitorRunRequest;
  body.innerHTML = '<p class="monitor-dialog-empty" role="status">Loading execution…</p>';
  if (!dialog.open) dialog.showModal();
  try {
    const run = await api(`/api/runs/${encodeURIComponent(runId)}`);
    if (!dialog.open || request !== monitorRunRequest) return;
    const target = state.monitorData?.target_seconds || 60;
    body.innerHTML = `<div class="monitor-dialog-detail"><div class="inspector-title"><h3>${esc(run.dag_id)}</h3>${statusBadge(run.status)}</div><dl class="detail-list">${[['Run ID',run.run_id],['Requested load date',run.load_date],['Started at · Bangkok',run.status === 'QUEUED' ? '—' : fmtDate(run.started_at)],['Finished at · Bangkok',fmtDate(run.finished_at)],['Duration',monitorRunDuration(run)],['Source rows',run.source_rows],['Loaded rows',run.loaded_rows],['Rejected rows',run.rejected_rows],['Reconciliation',run.reconciliation_status]].map(([name,value])=>`<dt>${name}</dt><dd>${esc(value ?? '—')}</dd>`).join('')}</dl>${monitorTimeKpi(run,target)}<details class="monitor-run-logs" ${showLogs ? 'open' : ''}><summary>Details &amp; logs</summary>${run.error_message ? `<p class="error-log">${esc(run.error_message)}</p>` : ''}${(run.tasks || []).map((task) => `<details class="monitor-run-task"><summary>${esc(task.task_id)} ${statusBadge(task.status)} · ${duration(task.duration_ms)}</summary>${task.message ? `<p>${esc(task.message)}</p>` : ''}${taskStepLog(task)}${task.stack_trace ? `<details><summary>Stack trace</summary><pre>${esc(task.stack_trace)}</pre></details>` : ''}</details>`).join('') || '<p class="muted">No task logs have been recorded.</p>'}</details><button class="action" onclick="openMonitorRunDag(this)" data-run-id="${esc(run.run_id)}" data-dag-id="${esc(run.dag_id)}">Open DAG run →</button></div>`;
  } catch (error) {
    if (dialog.open && request === monitorRunRequest)
      body.innerHTML = `<p class="monitor-dialog-empty" role="alert">Could not load execution: ${esc(error.message)}</p>`;
  }
}
function openMonitorRunDag(button) {
  $('monitorRunDialog').close();
  openRun(button.dataset.dagId, button.dataset.runId);
}
function setMonitorDurationMode(mode) {
  state.monitorDurationMode = mode === 'task' ? 'task' : 'dag';
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function setMonitorRunDurationDag(dagId) {
  const available = state.monitorData?.visible_dags || [];
  state.monitorRunDurationDag = available.includes(dagId) ? dagId : '';
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function monitorRunDurationDags(data) {
  const available = data.visible_dags || [...new Set((data.history_runs || data.runs || []).map((run) => run.dag_id))];
  if (state.monitorRunDurationDag && !available.includes(state.monitorRunDurationDag)) state.monitorRunDurationDag = '';
  return state.monitorRunDurationDag ? [state.monitorRunDurationDag] : available;
}
async function setMonitorHistory(scope, limit) {
  state.monitorHistoryScope = scope === 'load_date' ? 'load_date' : 'all';
  state.monitorHistoryLimit = [10, 25, 50].includes(Number(limit)) ? Number(limit) : 10;
  await refreshCurrentPage(true);
}
function setMonitorIncludeSkipped(value) {
  state.monitorIncludeSkipped = Boolean(value);
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function setMonitorDurationDag(dagId) {
  state.monitorDurationDag = dagId;
  state.monitorDurationTask = '';
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function setMonitorDurationTask(taskId) {
  state.monitorDurationTask = taskId;
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function monitorDurationSelection(data) {
  const dags = data.visible_dags || [];
  if (!dags.includes(state.monitorDurationDag)) {
    state.monitorDurationDag = dags[0] || '';
    state.monitorDurationTask = '';
  }
  const dagId = state.monitorDurationDag;
  const history = (data.task_duration_history || []).filter((task) => task.dag_id === dagId);
  const tasks = [
    ...new Set([...(data.tasks_by_dag?.[dagId] || []), ...history.map((task) => task.task_id)]),
  ].sort();
  if (state.monitorDurationTask && !tasks.includes(state.monitorDurationTask))
    state.monitorDurationTask = '';
  return { dags, dagId, tasks, history };
}
function monitorDurationPanel(data) {
  const { dags, dagId, tasks } = monitorDurationSelection(data);
  const runDags = monitorRunDurationDags(data);
  const runLegend = runDags.map((id) => `<span><i style="background:${dagStageColor(id)}"></i>${dagStageLabel(id)}</span>`).join('');
  const taskMode = state.monitorDurationMode === 'task';
  const scope = data.history_scope || state.monitorHistoryScope;
  const introduction = taskMode
    ? (state.monitorDurationTask
      ? 'One line for the selected task · One point per run · Oldest to newest · Click a point to inspect its log.'
      : 'All tasks in one DAG · One color per task · Oldest to newest · Click a point to inspect its log.')
    : 'One line per DAG · One point per run · Oldest to newest · Click a point to inspect its log.';
  const taskOptions = `<option value="" ${!state.monitorDurationTask ? 'selected' : ''}>All tasks</option>` +
    tasks.map((id) => `<option value="${esc(id)}" ${state.monitorDurationTask === id ? 'selected' : ''}>${esc(id)}</option>`).join('');
  const taskFilters = taskMode
    ? `<div class="monitor-duration-filters"><label>DAG<select aria-label="Duration DAG" onchange="setMonitorDurationDag(this.value)">${dags.map((id) => `<option value="${esc(id)}" ${id === dagId ? 'selected' : ''}>${esc(id)}</option>`).join('')}</select></label><label>Task<select aria-label="Duration task" onchange="setMonitorDurationTask(this.value)">${taskOptions}</select></label></div><label class="monitor-blocked-toggle"><input type="checkbox" ${state.monitorIncludeSkipped ? 'checked' : ''} onchange="setMonitorIncludeSkipped(this.checked)"> Include skipped checksum checks</label>`
    : `<div class="monitor-duration-filters"><label>DAG<select aria-label="Run duration DAG" onchange="setMonitorRunDurationDag(this.value)"><option value="" ${!state.monitorRunDurationDag ? 'selected' : ''}>All DAGs</option>${dags.map((id) => `<option value="${esc(id)}" ${id === state.monitorRunDurationDag ? 'selected' : ''}>${esc(id)}</option>`).join('')}</select></label></div>`;
  const dagChart = taskMode ? { labels: '' } : monitorDurationChart(data);
  return `<section class="panel monitor-chart"><div class="monitor-chart-heading"><div><h3>${taskMode ? (state.monitorDurationTask ? 'Task Instance Duration' : 'Task Duration History') : 'Run duration history'}</h3><p>${data.date_scope === 'range' ? esc(monitorDateScope(data)) : scope === 'all' ? 'Across load dates' : 'Selected load date only'} · Last ${data.history_limit || state.monitorHistoryLimit} runs per DAG · ${introduction}</p></div>${dagChart.labels}</div><div class="monitor-duration-controls"><div class="monitor-duration-switch" role="group" aria-label="Duration chart level"><button aria-pressed="${!taskMode}" class="${!taskMode ? 'selected' : ''}" onclick="setMonitorDurationMode('dag')">DAG runs</button><button aria-pressed="${taskMode}" class="${taskMode ? 'selected' : ''}" onclick="setMonitorDurationMode('task')">Task runs</button></div><div class="monitor-duration-filters">${data.date_scope === 'range' ? '' : `<label>History scope<select aria-label="Chart history scope" onchange="setMonitorHistory(this.value,state.monitorHistoryLimit)"><option value="all" ${state.monitorHistoryScope === 'all' ? 'selected' : ''}>Across load dates</option><option value="load_date" ${state.monitorHistoryScope === 'load_date' ? 'selected' : ''}>Selected load date</option></select></label>`}<label>History length<select aria-label="Chart history limit" onchange="setMonitorHistory(state.monitorHistoryScope,this.value)">${[10, 25, 50].map((n) => `<option value="${n}" ${n === state.monitorHistoryLimit ? 'selected' : ''}>Last ${n} runs</option>`).join('')}</select></label></div>${taskFilters}</div>${taskMode ? monitorTaskDurationChart(data) : `${dagChart.chart}<div class="monitor-chart-legend">${runLegend}<span class="monitor-red">– – Median duration (per DAG)</span></div>`}</section>`;
}
function measuredTaskAttempts(attempts) {
  return attempts.filter(
    (task) =>
      ['SUCCESS', 'FAILED'].includes(task.status) &&
      Number.isFinite(task.duration_ms) &&
      task.duration_ms >= 0,
  );
}
function medianDurationMs(attempts) {
  const values = measuredTaskAttempts(attempts)
    .map((task) => task.duration_ms)
    .sort((a, b) => a - b);
  if (!values.length) return null;
  const middle = Math.floor(values.length / 2);
  return values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2;
}
function secondsText(ms) {
  return ms == null ? 'N/A' : Number((ms / 1000).toFixed(2)) + 's';
}
function untimedTaskLinks(attempts) {
  const untimed = attempts.filter((task) => task.duration_ms == null && task.status !== 'SKIPPED');
  return untimed.length
    ? `<details class="task-untimed"><summary>${untimed.length} historical attempts: N/A timing</summary>${untimed.map((task) => `<p><button class="action" onclick="openDag('${task.dag_id}','${task.run_id}','${task.task_id}')">${esc(task.task_id)} · ${fmtDate(task.started_at)} · ${task.status} · N/A</button></p>`).join('')}</details>`
    : '';
}
function taskRunMedianBars(attempts, includeSkipped = false) {
  const median = medianDurationMs(attempts);
  const measured = measuredTaskAttempts(attempts);
  const ordered = attempts
    .slice()
    .sort(
      (a, b) =>
        (a.run_started_at || a.started_at).localeCompare(b.run_started_at || b.started_at) ||
        a.run_id.localeCompare(b.run_id),
    );
  const skipped = attempts.filter((task) => task.status === 'SKIPPED').length;
  const untimed = attempts.filter(
    (task) => task.duration_ms == null && task.status !== 'SKIPPED',
  ).length;
  const plotted = ordered.filter(
    (task) =>
      measured.includes(task) ||
      (includeSkipped &&
        task.status === 'SKIPPED' &&
        Number.isFinite(task.duration_ms) &&
        task.duration_ms >= 0),
  );
  const metrics = `<div class="task-chart-kpis"><span class="task-median-chip">– – <b>${secondsText(median)}</b> Median duration</span><span><b>${measured.length}</b> measured executions</span><span><b>${skipped}</b> skipped ${includeSkipped ? 'shown separately' : 'excluded'}</span><span><b>${untimed}</b> N/A</span></div>`;
  if (!plotted.length)
    return (
      metrics +
      '<div class="monitor-empty">No measured task runs for this selection. Missing durations are N/A, not zeroes.</div>' +
      untimedTaskLinks(attempts)
    );
  const width = ordered.length <= 10 ? 640 : ordered.length * 65 + 90;
  const right = width - 30,
    step = (width - 90) / Math.max(1, ordered.length);
  const maximum = Math.max(1000, ...plotted.map((task) => task.duration_ms)) * 1.25;
  const y = (ms) => 180 - (ms / maximum) * 150;
  const grid = [0, maximum / 2, maximum]
    .map(
      (ms) =>
        `<line x1="46" x2="${right}" y1="${y(ms)}" y2="${y(ms)}" stroke="#dce7e5"/><text x="36" y="${y(ms) + 4}" text-anchor="end">${secondsText(ms)}</text>`,
    )
    .join('');
  const bars = ordered
    .map((task, index) => {
      const x = 54 + index * step,
        barWidth = Math.min(36, step - 9),
        center = x + barWidth / 2;
      const hasBar = plotted.includes(task);
      const color =
        task.status === 'SKIPPED' ? '#abb8c4' : task.status === 'FAILED' ? '#cf4d4d' : '#168f84';
      const label = `${task.task_id} · ${fmtDate(task.started_at)} · Load date ${task.load_date || '—'} · ${secondsText(task.duration_ms)} · ${task.status} · Attempt ${task.attempt || 1}`;
      const when = new Date(task.run_started_at || task.started_at);
      const day = when.toLocaleDateString('en-GB', {
        timeZone: 'Asia/Bangkok',
        day: '2-digit',
        month: '2-digit',
      });
      const clock = when.toLocaleTimeString('en-GB', {
        timeZone: 'Asia/Bangkok',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });
      return `<a href="#" onclick="openDag('${task.dag_id}','${task.run_id}','${task.task_id}');return false" aria-label="${esc(label)}"><title>${esc(label)}</title>${hasBar ? `<rect class="monitor-task-bar ${task.status}" x="${x}" y="${180 - Math.max(1, 180 - y(task.duration_ms))}" width="${barWidth}" height="${Math.max(1, 180 - y(task.duration_ms))}" rx="3" fill="${color}"/><text x="${center}" y="${y(task.duration_ms) - 7}" text-anchor="middle">${secondsText(task.duration_ms)}</text>` : `<text x="${center}" y="174" text-anchor="middle">${task.status === 'SKIPPED' ? 'Skipped' : 'N/A'}</text>`}<text x="${center}" y="202" text-anchor="middle"><tspan x="${center}">${day}</tspan><tspan x="${center}" dy="15">${clock}</tspan></text></a>`;
    })
    .join('');
  const baseline =
    median == null
      ? ''
      : `<line class="monitor-median-line" x1="46" x2="${right}" y1="${y(median)}" y2="${y(median)}"/><text class="monitor-median-label" x="${right}" y="18" text-anchor="end">Median ${secondsText(median)}</text>`;
  return (
    metrics +
    `<div class="monitor-chart-scroll"><svg class="monitor-duration-chart" style="min-width:${width === 640 ? 0 : width}px" viewBox="0 0 ${width} 260" role="img" aria-label="Task duration by run with median baseline"><text x="46" y="18">Duration (seconds)</text>${grid}${bars}${baseline}<text x="${right}" y="248" text-anchor="end">Execution time (Asia/Bangkok)</text></svg></div><div class="monitor-chart-legend"><span><i class="raw"></i>Success</span><span><i style="background:#cf4d4d"></i>Failed</span>${includeSkipped ? '<span><i style="background:#abb8c4"></i>Skipped · excluded from median</span>' : ''}<span class="task-median-note">– – Median duration</span></div>` +
    untimedTaskLinks(attempts)
  );
}
function monitorTaskDurationChart(data) {
  const { history, tasks } = monitorDurationSelection(data);
  if (!state.monitorDurationTask)
    return allTaskDurationLines(history, tasks, state.monitorIncludeSkipped);
  const attempts = history.filter((task) => task.task_id === state.monitorDurationTask);
  return allTaskDurationLines(attempts, [state.monitorDurationTask], state.monitorIncludeSkipped,
    { singleTask: true, colorTasks: tasks });
}

function durationChartLayout(pointCount) {
  const host = state.currentPage === 'detail'
    ? document.querySelector('.task-inspector') : $('monitorContent');
  // One SVG unit = one CSS pixel. More runs add scroll width, not smaller fonts.
  const available = Math.max(760, Math.floor((host?.clientWidth || 802) - 42));
  // The default window (10 runs × 2 DAGs) fits the same canvas as task mode.
  const width = Math.max(available, pointCount <= 20 ? 760 : pointCount * 60 + 110);
  return { width, height: 340, left: 70, right: width - 32, top: 80, bottom: 260 };
}

function allTaskDurationLines(attempts, tasks, includeSkipped = false, options = {}) {
  const { singleTask = false, colorTasks = tasks } = options;
  const medianName = singleTask ? 'Median' : 'Overall median';
  const measured = measuredTaskAttempts(attempts);
  const skipped = attempts.filter((task) => task.status === 'SKIPPED').length;
  const untimed = attempts.filter((task) => task.duration_ms == null && task.status !== 'SKIPPED').length;
  const median = medianDurationMs(attempts);
  const plotted = attempts.filter((task) => measured.includes(task) ||
    (includeSkipped && task.status === 'SKIPPED' && Number.isFinite(task.duration_ms) && task.duration_ms >= 0));
  const metrics = `<div class="task-chart-kpis"><span class="task-median-chip">– – <b>${secondsText(median)}</b> ${singleTask ? 'Median duration' : medianName}</span>${singleTask ? '' : `<span><b>${tasks.length}</b> tasks</span>`}<span><b>${measured.length}</b> measured executions</span><span><b>${skipped}</b> skipped ${includeSkipped ? 'shown separately' : 'excluded'}</span><span><b>${untimed}</b> N/A</span></div>`;
  if (!plotted.length)
    return metrics + '<div class="monitor-empty">No measured task runs for this DAG. Missing durations are N/A, not zeroes.</div>' + untimedTaskLinks(attempts);

  const runMap = new Map();
  for (const task of attempts) {
    const time = task.run_started_at || task.started_at;
    const current = runMap.get(task.run_id);
    if (!current || time < current.time) runMap.set(task.run_id, { id: task.run_id, time });
  }
  const runs = [...runMap.values()].sort((a,b) => a.time.localeCompare(b.time) || a.id.localeCompare(b.id));
  const {width, height, left, right, top, bottom} = durationChartLayout(runs.length);
  const x = (index) => runs.length === 1 ? (left + right) / 2 : left + index * (right - left) / (runs.length - 1);
  const maximum = Math.max(1000, ...plotted.map((task) => task.duration_ms)) * 1.25;
  const y = (ms) => bottom - ms / maximum * (bottom - top);
  const colors = ['#168f84','#6489cc','#9b59aa','#be7d12','#d45772','#536f98',
    '#6c8d28','#bc653e','#7660ce','#248ca9','#9c843c','#ac4c8e',
    '#577b55','#4478be','#b15e4f','#8b8429','#4c8582','#89618d'];
  const grid = [0,maximum/4,maximum/2,maximum*3/4,maximum].map((ms) =>
    `<line x1="${left}" x2="${right}" y1="${y(ms)}" y2="${y(ms)}" stroke="#dce7e5"/><text x="${left-10}" y="${y(ms)+4}" text-anchor="end">${secondsText(ms)}</text>`).join('');
  const ticks = runs.map((run,index) => {
    const time = new Date(run.time);
    const day = time.toLocaleDateString('en-GB',{timeZone:'Asia/Bangkok',day:'2-digit',month:'2-digit'});
    const clock = time.toLocaleTimeString('en-GB',{timeZone:'Asia/Bangkok',hour:'2-digit',minute:'2-digit',second:'2-digit'});
    return `<text x="${x(index)}" y="282" text-anchor="middle"><tspan x="${x(index)}">${day}</tspan><tspan x="${x(index)}" dy="15">${clock}</tspan></text>`;
  }).join('');
  const series = tasks.map((taskId,index) => {
    const color = colors[Math.max(0, colorTasks.indexOf(taskId)) % colors.length];
    const byRun = new Map(plotted.filter((task) => task.task_id === taskId).map((task) => [task.run_id,task]));
    let path = '', connected = false;
    const points = [];
    runs.forEach((run,runIndex) => {
      const task = byRun.get(run.id);
      if (!task) { connected = false; return; }
      const px = x(runIndex), py = y(task.duration_ms);
      path += `${connected ? 'L' : 'M'}${px},${py} `;
      connected = true;
      const label = `${taskId} · ${fmtDate(task.started_at)} · ${secondsText(task.duration_ms)} · ${task.status} · Attempt ${task.attempt || 1} · Load date ${task.load_date || '—'}`;
      points.push(`<a href="#" onclick="openDag('${task.dag_id}','${task.run_id}','${task.task_id}');return false" aria-label="${esc(label)}"><title>${esc(label)}</title><circle class="monitor-task-point" cx="${px}" cy="${py}" r="4" fill="${color}" ${task.status === 'SKIPPED' ? 'stroke="#abb8c4" stroke-width="2"' : task.status === 'FAILED' ? 'stroke="#cf4d4d" stroke-width="2"' : ''}/></a>`);
    });
    return `<g class="monitor-task-series" data-task="${esc(taskId)}"><path d="${path.trim()}" fill="none" stroke="${color}" stroke-width="2.5"/>${points.join('')}</g>`;
  }).join('');
  const baseline = median == null ? '' : `<line class="monitor-median-line" x1="${left}" x2="${right}" y1="${y(median)}" y2="${y(median)}"/><text class="monitor-median-label" x="${right}" y="38" text-anchor="end">${medianName} ${secondsText(median)}</text>`;
  const legend = tasks.map((taskId) => `<button type="button" onclick="setMonitorDurationTask('${taskId}')" title="View ${esc(taskId)} duration history and median"><i style="background:${colors[Math.max(0,colorTasks.indexOf(taskId))%colors.length]}"></i>${esc(taskId)}</button>`).join('');
  const note = singleTask
    ? 'One line is the selected task, with one point per measured run. The red dashed line is its median duration across measured SUCCESS / FAILED executions, not an SLA. Click a point for its run log.'
    : 'Each color is one task. Click a point for its run log, or a task name for its individual line. The red dashed line is the median across all measured task executions shown, not the DAG runtime or a per-task SLA.';
  return metrics + `<div class="monitor-chart-scroll"><svg class="monitor-duration-chart monitor-history-chart monitor-all-tasks-chart" style="width:${width}px;height:${height}px" viewBox="0 0 ${width} ${height}" role="img" aria-label="${singleTask ? 'Selected task duration history, one line with median baseline' : 'All task durations by run, one colored line per task'}"><text x="${left}" y="18">Duration (seconds)</text>${grid}${series}${baseline}${ticks}<text x="${right}" y="326" text-anchor="end">Execution time (Asia/Bangkok)</text></svg></div><div class="monitor-chart-legend monitor-task-legend">${legend}<span class="task-median-note">– – ${singleTask ? 'Median duration' : medianName}</span></div><p class="monitor-task-chart-note">${note} Skipped checks are excluded from the median. Gaps mean no measured execution. Queued duration is not recorded.</p>` + untimedTaskLinks(attempts);
}
function monitorDurationChart(data) {
  const selectedDags = monitorRunDurationDags(data);
  const history = (data.history_runs || data.runs || [])
    .filter((run) => selectedDags.includes(run.dag_id) && Number.isFinite(run.duration_ms) && run.duration_ms >= 0 && ['SUCCESS', 'FAILED'].includes(run.status))
    .slice(0, (data.history_limit || state.monitorHistoryLimit) * (selectedDags.length || 1))
    .reverse();
  if (!history.length)
    return { labels: '', chart: '<div class="monitor-empty">No completed runs to chart for this load date</div>' };
  const baselines = [...new Set(history.map((run) => run.dag_id))].map((dagId) => ({
    dagId,
    name: dagStageLabel(dagId),
    median: medianDurationMs(history.filter((run) => run.dag_id === dagId)),
  }));
  const maximum = Math.max(1, ...history.map((run) => (run.duration_ms / 1000) * 1.25));
  const {width: chartWidth, height, top, bottom, left, right} = durationChartLayout(history.length);
  const y = (seconds) => bottom - (seconds / maximum) * (bottom - top);
  const x = (index) => history.length === 1
    ? (left + right) / 2
    : left + index * (right - left) / (history.length - 1);
  const grid = [0, maximum / 4, maximum / 2, maximum * 3 / 4, maximum]
    .map(
      (value) =>
        `<line x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}" stroke="#dce7e5"/><text x="${left - 10}" y="${y(value) + 4}" text-anchor="end">${Math.round(value)}s</text>`,
    )
    .join('');
  const series = baselines.map((item) => {
    const color = dagStageColor(item.dagId);
    const runs = history.map((run, index) => ({run, index})).filter(({run}) => run.dag_id === item.dagId);
    // Connect only runs of this DAG. A single measured run is one real point,
    // never a fabricated line to zero or a point copied from the other DAG.
    const path = runs.map(({run, index}, n) => `${n ? 'L' : 'M'}${x(index)},${y(run.duration_ms / 1000)}`).join(' ');
    const points = runs.map(({run, index}) => {
      const px = x(index), py = y(run.duration_ms / 1000);
      const label = `${item.name} · ${fmtDate(run.started_at)} · ${secondsText(run.duration_ms)} · ${run.status} · Load date ${run.load_date || '—'}`;
      return `<a href="#" onclick="openRun('${run.dag_id}','${run.run_id}');return false" aria-label="${esc(label)}"><title>${esc(label)}</title><circle class="monitor-dag-point" cx="${px}" cy="${py}" r="4" fill="${color}" stroke="${run.status === 'FAILED' ? '#cf4d4d' : '#ffffff'}" stroke-width="2"/><text x="${px}" y="${py - 11}" text-anchor="middle">${Math.round(run.duration_ms / 1000)}s</text></a>`;
    }).join('');
    return `<g class="monitor-dag-series" data-dag="${esc(item.dagId)}"><path d="${path}" fill="none" stroke="${color}" stroke-width="2.5"/>${points}</g>`;
  }).join('');
  const tickInterval = Math.max(1, Math.ceil(history.length / 8));
  const ticks = history.map((run, index) => {
    if (index % tickInterval && index !== history.length - 1) return '';
    const time = new Date(run.started_at);
    const day = time.toLocaleDateString('en-GB', {timeZone:'Asia/Bangkok',day:'2-digit',month:'2-digit'});
    const clock = time.toLocaleTimeString('en-GB', {timeZone:'Asia/Bangkok',hour:'2-digit',minute:'2-digit'});
    return `<text x="${x(index)}" y="282" text-anchor="middle"><tspan x="${x(index)}">${day}</tspan><tspan x="${x(index)}" dy="15">${clock}</tspan></text>`;
  }).join('');
  const measuredBaselines = baselines.filter((item) => item.median != null);
  const labels = `<div class="monitor-dag-summary"><div>Duration (seconds)</div>${measuredBaselines.map((item) => `<div class="monitor-red">${esc(item.name)} Median ${secondsText(item.median)}</div>`).join('')}</div>`;
  const medianLines = measuredBaselines.map((item) =>
    `<line class="monitor-median-line" data-dag="${esc(item.dagId)}" x1="${left}" x2="${right}" y1="${y(item.median / 1000)}" y2="${y(item.median / 1000)}"/>`
  ).join('');
  return { labels, chart: `<div class="monitor-chart-scroll"><svg class="monitor-duration-chart monitor-history-chart monitor-dag-lines-chart" style="width:${chartWidth}px;height:${height}px" viewBox="0 0 ${chartWidth} ${height}" role="img" aria-label="DAG duration history, one colored line per DAG with red dashed median baselines">${grid}${series}<g class="monitor-dag-baselines" pointer-events="none">${medianLines}</g>${ticks}<text x="${right}" y="326" text-anchor="end">Execution time (Asia/Bangkok)</text></svg></div><p class="monitor-task-chart-note">Each color is one DAG, with one point per measured run. A DAG with one run shows one point until more runs are available. Median uses measured SUCCESS / FAILED runs of the same DAG in this history window, not an SLA or failure threshold.</p>` };
}
const DWH_TABLES = ['dim_date', 'dim_branch', 'dim_customer', 'dim_pet', 'dim_employee',
  'dim_product', 'fct_visits', 'fct_invoice_lines', 'fct_payments'];

function warehouseCoverageRows(warehouse) {
  return DWH_TABLES.map((table) => {
    const item = warehouse?.tables?.find((entry) => entry.table === table);
    const report = item?.last_verified_load;
    // Dates come from source partitions, never run count or dim_date row count.
    const dates = [...new Set(report?.source_dates || [])].sort();
    const verified = report?.reconciliation_status === 'PASSED' && dates.length > 0 &&
      dates.at(-1) === report.as_of_date && Number.isInteger(item?.rows) &&
      item.rows === report.actual_rows && report.actual_rows === report.expected_rows;
    return { table, rows: item?.rows ?? null, report, dates, verified };
  });
}

function monitorWarehouseCoverage(data) {
  const warehouse = data.warehouse;
  const warehouseDag = warehouse?.dag_id || 'wph_stg_to_postgres';
  const heading = `<div class="panel-heading coverage-heading"><div><h3>DWH Load Coverage</h3><p>Current cumulative warehouse · 6 dimensions + 3 facts</p></div><button class="action" onclick="openDag('${esc(warehouseDag)}')">Open DWH DAG →</button></div>`;
  if (!warehouse || warehouse.error) return `<section class="panel warehouse-coverage">${heading}<div class="coverage-unavailable" role="status">${esc(warehouse?.error || 'DWH status unavailable. Click Refresh to load it.')}</div></section>`;
  const items = warehouseCoverageRows(warehouse);
  const checked = items.filter((item) => item.verified);
  const commonDates = checked.length === items.length && items.every((item) =>
    JSON.stringify(item.dates) === JSON.stringify(items[0].dates));
  const range = commonDates
    ? `${items[0].dates[0]} → ${items[0].report.as_of_date}`
    : checked.length ? 'Tables have different or unverified coverage' : 'No verified DWH load yet';
  const dateCount = commonDates ? `${items[0].dates.length} source dates loaded` : 'Check each table below';
  const selected = data.date_to || data.selected_load_date;
  const behind = checked.filter((item) => selected && item.report.as_of_date < selected).length;
  const summary = `<div class="coverage-summary"><div><small>Verified coverage</small><strong>${esc(range)}</strong><span>${esc(dateCount)}</span></div><div><small>Tables verified</small><strong>${checked.length} / ${items.length}</strong><span>${behind ? `${behind} behind selected date ${esc(selected)}` : 'Last verified rows match current counts'}</span></div></div>`;
  const body = items.map((item) => {
    const report = item.report;
    const task = (data.current_tasks || []).find((entry) => entry.dag_id === warehouseDag && entry.task_id === item.table);
    const lagging = item.verified && selected && report.as_of_date < selected;
    const stateLabel = !report ? 'Not loaded' : !item.verified ? 'Check required' : lagging ? 'Behind selected date' : 'Verified';
    const checkClass = !report ? 'idle' : !item.verified ? 'error' : lagging ? 'warning' : 'verified';
    // The last failed/running attempt is separate from the last committed load.
    const attempt = task && ['FAILED','BLOCKED','RUNNING','QUEUED'].includes(task.status)
      ? `<small class="coverage-attempt">Latest attempt: ${esc(task.status.toLowerCase())}</small>` : '';
    const logRun = task?.run_id || report?.run_id;
    const log = logRun ? `<button class="action" onclick="openAlertDetails('${esc(warehouseDag)}','${esc(logRun)}','${item.table}')" aria-label="View log for ${item.table}">View log</button>` : '—';
    return `<tr><td><b>${item.table}</b><small class="coverage-kind">${item.table.startsWith('dim_') ? 'Dimension' : 'Fact'}</small></td><td class="coverage-number">${item.rows == null ? '—' : Number(item.rows).toLocaleString('en-US')}</td><td>${esc(item.dates[0] || '—')}</td><td><b>${esc(report?.as_of_date || '—')}</b></td><td class="coverage-number">${item.dates.length || '—'}</td><td><span class="coverage-check ${checkClass}">${stateLabel}</span>${attempt}</td><td>${log}</td></tr>`;
  }).join('');
  return `<section id="warehouseCoverage" class="panel warehouse-coverage">${heading}${summary}<div class="table-panel"><table class="coverage-table"><thead><tr><th>Table</th><th>Rows</th><th>First source date</th><th>Loaded through</th><th>Dates loaded</th><th>Check</th><th>Action</th></tr></thead><tbody>${body}</tbody></table></div><p class="coverage-note">${warehouse.destination === 'sqlite' ? 'Current local SQLite' : 'Current Supabase PostgreSQL'}, not a historical snapshot. Dates loaded counts distinct source partitions, not executions or calendar days. The To date highlights tables behind the end of the selected range; it does not rewind this warehouse. ${warehouse.destination === 'sqlite' ? 'Drive publication is verified separately in the DWH run log.' : 'See the run log for PostgreSQL readback and reconciliation.'}</p></section>`;
}
function setMonitorTaskFilter(filter) {
  if (!['QUEUED', 'RUNNING', 'SUCCESS', 'FAILED'].includes(filter)) return closeMonitorTasks();
  state.monitorTaskFilter = filter;
  state.monitorTaskSearch = '';
  state.monitorTaskPage = 0;
  state.monitorTaskDetail = null;
  state.monitorTaskRequest += 1;
  $('monitorTaskSearch').value = '';
  renderMonitorTaskDialog();
  const dialog = $('monitorTaskDialog');
  if (!dialog.open) dialog.showModal();
}
function closeMonitorTasks() {
  state.monitorTaskRequest += 1;
  state.monitorTaskDetail = null;
  state.monitorTaskFilter = 'issues';
  const dialog = $('monitorTaskDialog');
  if (dialog?.open) dialog.close();
}
function monitorDialogTasks() {
  const query = state.monitorTaskSearch.trim().toLowerCase();
  return (state.monitorData?.current_tasks || []).filter((task) =>
    (state.monitorTaskFilter === 'SUCCESS' ? ['SUCCESS', 'SKIPPED'].includes(task.status) : task.status === state.monitorTaskFilter)
    && (!query || [task.task_id, task.dag_id, task.load_date].some((value) => String(value || '').toLowerCase().includes(query))),
  );
}
function searchMonitorTasks(value) {
  state.monitorTaskSearch = value;
  state.monitorTaskPage = 0;
  renderMonitorTaskDialog();
}
function pageMonitorTasks(page) {
  state.monitorTaskPage = Math.max(0, page);
  renderMonitorTaskDialog();
  $('monitorTaskDialogBody').scrollTop = 0;
}
function renderMonitorTaskDialog() {
  const titles = { QUEUED: 'Queued tasks', RUNNING: 'Running tasks', SUCCESS: 'Successful / unchanged tasks', FAILED: 'Failed tasks' };
  $('monitorTaskDialogTitle').textContent = titles[state.monitorTaskFilter] || 'Tasks';
  const tasks = monitorDialogTasks();
  const size = 25;
  const pages = Math.max(1, Math.ceil(tasks.length / size));
  const page = Math.min(state.monitorTaskPage, pages - 1);
  state.monitorTaskPage = page;
  $('monitorTaskDialogScope').textContent = `${monitorDateScope(state.monitorData || {})} · ${tasks.length.toLocaleString('en-US')} task-date results · Asia/Bangkok`;
  $('monitorTaskDialogControls').hidden = false;
  $('monitorTaskDialogFooter').hidden = false;
  $('monitorTaskDialogBody').innerHTML = tasks.length ? `<table class="monitor-dialog-table"><thead><tr><th>Task / DAG</th><th>Status</th><th>Load date</th><th>Executed at</th><th>Action</th></tr></thead><tbody>${tasks.slice(page * size, (page + 1) * size).map((task, offset) => `<tr><td><b>${esc(task.task_id)}</b><small class="monitor-task-dag">${esc(task.dag_id)}</small></td><td>${statusBadge(task.status)}${task.status === 'FAILED' ? issueHtml(task, true) : ''}</td><td>${esc(task.load_date)}</td><td>${fmtDate(task.started_at)}</td><td><button class="action" onclick="openMonitorTask(${page * size + offset})">Details / Logs →</button></td></tr>`).join('')}</tbody></table>` : '<div class="monitor-dialog-empty">No tasks match this status and search in the selected date range.</div>';
  $('monitorTaskDialogFooter').innerHTML = `<span>${tasks.length ? `Showing ${page * size + 1}–${Math.min((page + 1) * size, tasks.length)} of ${tasks.length.toLocaleString('en-US')}` : '0 tasks'}</span><div><button class="action" ${page === 0 ? 'disabled' : ''} onclick="pageMonitorTasks(${page - 1})">Previous</button><span>${page + 1} / ${pages}</span><button class="action" ${page + 1 >= pages ? 'disabled' : ''} onclick="pageMonitorTasks(${page + 1})">Next</button></div>`;
}
async function openMonitorTask(index) {
  const selected = monitorDialogTasks()[index];
  if (!selected) return;
  const request = ++state.monitorTaskRequest;
  $('monitorTaskDialogControls').hidden = true;
  $('monitorTaskDialogFooter').hidden = true;
  $('monitorTaskDialogBody').innerHTML = '<div class="monitor-dialog-empty" role="status">Loading task details…</div>';
  try {
    const run = await api(`/api/runs/${encodeURIComponent(selected.run_id)}`);
    if (request !== state.monitorTaskRequest || !$('monitorTaskDialog').open) return;
    const task = run.tasks.find((entry) => entry.task_id === selected.task_id);
    if (!task) throw new Error('Task was not found in this run.');
    state.monitorTaskDetail = {run, task};
    state.monitorTaskDetailTab = task.status === 'FAILED' ? 'logs' : 'details';
    renderMonitorTaskDetail();
  } catch (error) {
    if (request !== state.monitorTaskRequest || !$('monitorTaskDialog').open) return;
    $('monitorTaskDialogBody').innerHTML = `<div class="monitor-dialog-detail"><button class="action" onclick="backToMonitorTasks()">← Back to tasks</button><p role="alert">Could not load task: ${esc(error.message)}</p><button class="action" onclick="openMonitorTask(${index})">Try again</button></div>`;
  }
}
function backToMonitorTasks() {
  state.monitorTaskRequest += 1;
  state.monitorTaskDetail = null;
  renderMonitorTaskDialog();
  $('monitorTaskDialogBody').scrollTop = 0;
}
function setMonitorTaskDetailTab(tab) {
  state.monitorTaskDetailTab = tab;
  renderMonitorTaskDetail();
}
function retryMonitorTask() {
  const detail = state.monitorTaskDetail;
  if (!detail || ['RUNNING', 'QUEUED'].includes(detail.task.status)) return;
  closeMonitorTasks();
  retryTask(detail.run.run_id, detail.task.task_id);
}
function renderMonitorTaskDetail() {
  const {run, task} = state.monitorTaskDetail;
  const logs = state.monitorTaskDetailTab === 'logs';
  const failed = ['FAILED', 'BLOCKED'].includes(task.status);
  const content = logs ? `<div class="log-box ${failed ? 'error-log' : 'normal-log'}">${failed ? issueHtml(task) : `<p>${esc(task.message || 'No result recorded yet.')}</p>`}${taskStepLog(task)}${taskChecksumLog(run.dag_id, task)}${task.stack_trace ? `<details><summary>Stack trace</summary><pre>${esc(task.stack_trace)}</pre></details>` : ''}</div>` : `<div class="metrics compact">${[['Source', task.source_rows], ['Loaded', task.loaded_rows], ['Rejected', task.rejected_rows], ['Duration', duration(task.duration_ms)]].map(([label, value]) => `<div class="metric"><small>${label}</small><strong>${esc(value ?? '—')}</strong></div>`).join('')}</div><dl class="detail-list">${[['DAG', run.dag_id], ['Load date', run.load_date], ['Run ID', run.run_id], ['Executed (Bangkok)', fmtDate(task.started_at)], ['Attempt', task.attempt || 1], ['Phase', task.phase], ['Processing mode', runProcessingMode(run)], ['Source path', task.source_path], ['Target path', task.target_path], ...(taskLoadRules[run.dag_id] ? [] : [['Checksum', task.checksum], ['Message', task.message]])].map(([label, value]) => `<dt>${label}</dt><dd>${esc(value ?? '—')}</dd>`).join('')}${taskLoadCondition(run.dag_id, task)}</dl>`;
  $('monitorTaskDialogBody').innerHTML = `<div class="monitor-dialog-detail"><button class="action" onclick="backToMonitorTasks()">← Back to tasks</button><div class="inspector-title"><h3>${esc(task.task_id)}</h3>${statusBadge(task.status)}</div><div class="tabs" role="group" aria-label="Task detail view"><button aria-pressed="${!logs}" class="${!logs ? 'active' : ''}" onclick="setMonitorTaskDetailTab('details')">Details</button><button aria-pressed="${logs}" class="${logs ? 'active' : ''}" onclick="setMonitorTaskDetailTab('logs')">Logs</button></div>${content}${['RUNNING', 'QUEUED'].includes(task.status) ? '<p class="muted">Task is in progress. No re-run is available while it is active.</p>' : '<button class="primary" onclick="retryMonitorTask()">↻ Re-run this task</button>'}</div>`;
  $('monitorTaskDialogBody').scrollTop = 0;
}
function scrollToAlertLog() {
  $('monitorAlertLog')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
}
function setMonitorAlertTab(tab) {
  state.monitorAlertTab = tab;
  state.monitorAlertPage = 0;
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function setMonitorBlockedAlerts(include) {
  state.monitorIncludeBlocked = include;
  state.monitorAlertPage = 0;
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function setMonitorAlertPage(page) {
  state.monitorAlertPage = Math.max(0, page);
  if (state.monitorData) renderMonitoring(state.monitorData);
}
function monitorAlertEvents(data) {
  const history =
    data.alert_history ||
    (data.active_alerts || []).map((task) => ({ ...task, resolution: 'ACTIVE' }));
  return history.filter((task) => state.monitorIncludeBlocked || task.status !== 'BLOCKED');
}
function monitorAlertLog(data) {
  const all = monitorAlertEvents(data);
  const active = all.filter((task) => task.resolution === 'ACTIVE');
  const resolved = all.filter((task) => task.resolution === 'RESOLVED');
  const selected =
    state.monitorAlertTab === 'active'
      ? active
      : state.monitorAlertTab === 'resolved'
        ? resolved
        : all;
  const pageSize = 10;
  const pages = Math.max(1, Math.ceil(selected.length / pageSize));
  const page = Math.min(state.monitorAlertPage, pages - 1);
  const visible = selected.slice(page * pageSize, (page + 1) * pageSize);
  const tabs = [
    ['all', 'All alerts', all.length],
    ['active', 'Active', active.length],
    ['resolved', 'Resolved', resolved.length],
  ];
  const phaseLabels = {
    PREFLIGHT: 'Preflight',
    DEPENDENCY: 'Dependency',
    VALIDATE_LOAD: 'Validate / load',
    TRANSFORM_LOAD: 'Transform / load',
    RUNNER: 'Runner',
  };
  return `<section id="monitorAlertLog" class="panel monitor-alert-log"><div class="panel-heading"><div><h3>Alert Log</h3><p>Failure events in the selected load-date range, including resolved errors. Successful retries do not delete the original log.</p></div><span class="alert-open-count ${active.length ? 'has-alerts' : ''}">${active.length} active</span></div><div class="monitor-alert-controls"><div class="monitor-alert-tabs" role="tablist" aria-label="Alert log filter">${tabs.map(([value, label, count]) => `<button role="tab" aria-selected="${state.monitorAlertTab === value}" class="${state.monitorAlertTab === value ? 'selected' : ''}" onclick="setMonitorAlertTab('${value}')">${label}<b>${count}</b></button>`).join('')}</div><label class="monitor-blocked-toggle"><input type="checkbox" ${state.monitorIncludeBlocked ? 'checked' : ''} onchange="setMonitorBlockedAlerts(this.checked)"> Include blocked tasks</label></div><div class="table-panel"><table class="monitor-alert-table"><thead><tr><th>Load date</th><th>Executed at</th><th>DAG / Run</th><th>Task</th><th>Phase</th><th>Error</th><th>Resolution</th><th>Action</th></tr></thead><tbody>${visible.length ? visible.map((task) => `<tr class="monitor-alert-record ${task.status}"><td>${esc(task.load_date)}</td><td>${fmtDate(task.started_at)}</td><td><b>${esc(task.dag_id)}</b><code class="monitor-alert-run">${esc(task.run_id)}</code></td><td><b>${esc(task.task_id)}</b><small class="monitor-task-dag">Attempt ${task.attempt || 1}</small></td><td><span class="phase-label">${esc(phaseLabels[task.phase] || task.phase || 'Unknown')}</span></td><td>${issueHtml(task, true)}</td><td><span class="alert-resolution ${esc(task.resolution)}">${esc(task.resolution)}</span></td><td class="monitor-task-actions"><button class="action" onclick="openAlertDetails('${task.dag_id}','${task.run_id}','${task.task_id}')">View log</button>${task.resolution === 'ACTIVE' && task.dag_id !== 'wph_dwh_to_crm' ? `<button class="action" onclick="retryTask('${task.run_id}','${task.task_id}')">Retry task</button>` : ''}</td></tr>`).join('') : `<tr><td colspan="8" class="empty">${state.monitorAlertTab === 'active' ? 'No active alerts. Previous failures are available under All alerts.' : 'No alert events in the selected load-date range and filters.'}</td></tr>`}</tbody></table></div><div class="monitor-alert-footer"><span>${selected.length ? `Showing ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, selected.length)} of ${selected.length} alert events` : '0 alert events'} · Historical statuses are retained.</span><div><button class="action" ${page === 0 ? 'disabled' : ''} onclick="setMonitorAlertPage(${page - 1})">Previous</button><span>${page + 1} / ${pages}</span><button class="action" ${page + 1 >= pages ? 'disabled' : ''} onclick="setMonitorAlertPage(${page + 1})">Next</button></div></div></section>`;
}
function renderMonitoring(data) {
  const counts = data.task_counts;
  const cards = [
    ['QUEUED', 'Queued', counts.queued],
    ['RUNNING', 'Running', counts.running],
    ['SUCCESS', 'Successful / unchanged', counts.success],
    ['FAILED', 'Failed', counts.failed],
  ];
  const visible = new Set(data.visible_dags || MONITOR_STAGES.map(([id]) => id));
  const stages = MONITOR_STAGES.filter(([id]) => visible.has(id));
  const latest = stages.filter(([id]) => data.latest_by_dag?.[id]);
  const idle = stages.filter(([id]) => !data.latest_by_dag?.[id]);
  const expanded = (id) => $(id)?.open ? 'open' : '';
  $('monitorContent').innerHTML =
    `<p class="monitor-overview-scope">Load-date range: <strong>${esc(monitorDateScope(data))}</strong> · Latest attempt per DAG, load date and task.</p>
    <div class="monitor-stat-grid">${cards.map(([status, label, count]) => `<button class="panel monitor-stat ${status}" aria-haspopup="dialog" onclick="setMonitorTaskFilter('${status}')"><span>${label}</span><strong>${count}</strong><small>View tasks in popup ↗</small></button>`).join('')}</div>
    <section class="monitor-latest" aria-label="Latest Execution"><h3>Latest Execution</h3>
    ${latest.length ? `<div class="monitor-run-grid">${latest.map(([id]) => monitorRunCard(id, data.latest_by_dag[id])).join('')}</div>` : '<p class="muted">No stage executions match the selected filters.</p>'}
    ${idle.length ? `<p class="monitor-idle">Not run in this range: ${idle.map(([,name]) => name).join(' · ')}</p>` : ''}</section>
    ${monitorRunHistory(data)}
    <details id="monitorPerformanceDisclosure" class="panel monitor-disclosure" ${expanded('monitorPerformanceDisclosure')}><summary>Duration trends</summary><div class="monitor-chart-grid">${monitorDurationPanel(data)}</div></details>
    <details id="monitorCoverageDisclosure" class="panel monitor-disclosure" ${expanded('monitorCoverageDisclosure')}><summary>Warehouse coverage</summary>${monitorWarehouseCoverage(data)}</details>
    <details id="monitorAlertsDisclosure" class="panel monitor-disclosure" ${expanded('monitorAlertsDisclosure')}><summary>Alert Log · ${monitorAlertEvents(data).length} events</summary>${monitorAlertLog(data)}</details>`;
  if ($('monitorTaskDialog')?.open && !$('monitorTaskDialogControls').hidden) renderMonitorTaskDialog();
}

// Resize redraws only presentation, never re-fetches data or triggers a job.
let chartResizeTimer = null;
window.addEventListener?.('resize', () => {
  if (chartResizeTimer) window.clearTimeout(chartResizeTimer);
  chartResizeTimer = window.setTimeout(() => {
    if (state.currentPage === 'monitoring' && state.monitorData) renderMonitoring(state.monitorData);
    else if (state.currentPage === 'detail' && state.detailTab === 'grid' && state.inspectorTab === 'duration') renderRunExplorer();
  }, 120);
});

// Application bootstrap.
async function init() {
  $('dagRefreshControls').innerHTML = refreshControlsHtml();
  $('monitorRefreshControls').innerHTML = refreshControlsHtml(false);
  await refreshCurrentPage();
  state.dags.forEach((dag) =>
    $('monitorDag').insertAdjacentHTML(
      'beforeend',
      `<option value="${dag.dag_id}">${dag.dag_id}</option>`,
    ),
  );
}
init().catch((error) => toast(error.message, true));
