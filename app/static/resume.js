// Full-pipeline recovery (Data Operations › wph_full_pipeline). Shows, for the selected parent run:
// - a FAILED run: its child recovery attempts, 18-file STG readiness and the resume plan, with "Resume pipeline";
// - a resumed run: which failed run it resumes and which stages were reused or executed;
// - a failed run that was already resumed: a link to the resume run.
// The readiness check reads storage (checksums), so it runs when a failed run is selected or on "Re-check", never on a timer.
// Cached per run AND per page view: opening the run again (openDag) re-checks; auto-refresh re-renders reuse it.
const resumeState = { runId: null, view: null, data: null, loading: false, error: null, starting: false };
const RESUME_TIMEOUT_MS = 90000;

function resumeStepLabel(step) {
  return { wph_raw_to_stg: 'RAW → STG', wph_stg_to_postgres: 'STG → PostgreSQL', wph_crm_daily_ops: 'CRM Daily Ops' }[step] || step;
}

async function loadResumeStatus(runId, force = false) {
  if (!force && resumeState.runId === runId && resumeState.view === state.viewVersion) return;
  Object.assign(resumeState, { runId, view: state.viewVersion, data: null, error: null, loading: true, startedAt: Date.now() });
  if (state.activeRun?.run_id === runId) renderRunExplorer();
  tickResumeElapsed(runId);
  try {
    const data = await api(`/api/runs/${encodeURIComponent(runId)}/resume`, { signal: AbortSignal.timeout(RESUME_TIMEOUT_MS) });
    if (resumeState.runId === runId) resumeState.data = data;
  } catch (error) {
    // 404 = this server process predates the resume API (no auto-reload): it must be restarted to serve it.
    if (resumeState.runId === runId) resumeState.error = error.message === 'Not Found'
      ? 'The running server does not have the Resume API yet. Restart the app server (./run.sh), then press Re-check.'
      : error.message;
  } finally {
    if (resumeState.runId === runId) resumeState.loading = false;
    if (state.activeRun?.run_id === runId) renderRunExplorer();
  }
}

// Live elapsed-seconds text while the readiness check is in flight (one short timeout chain; stops when done).
function tickResumeElapsed(runId) {
  if (!resumeState.loading || resumeState.runId !== runId) return;
  const el = document.getElementById('resumeElapsed');
  if (el) el.textContent = `${Math.floor((Date.now() - resumeState.startedAt) / 1000)} s`;
  window.setTimeout(() => tickResumeElapsed(runId), 1000);
}

async function resumePipeline(runId) {
  if (resumeState.starting) return;
  resumeState.starting = true;
  renderRunExplorer();
  try {
    const queued = await api(`/api/runs/${encodeURIComponent(runId)}/resume`, { method: 'POST', signal: AbortSignal.timeout(RESUME_TIMEOUT_MS) });
    toast('Pipeline resume queued · completed stages are re-verified and reused');
    Object.assign(resumeState, { runId: null, view: null, data: null, error: null });
    await openDag('wph_full_pipeline', queued.run_id);
  } catch (error) {
    toast(error.message, true);
    loadResumeStatus(runId, true);
  } finally {
    resumeState.starting = false;
  }
}

function resumeStagesHtml(stages, run) {
  return `<ol class="resume-stages">${stages.map((stage) => {
    const task = run?.tasks?.find((item) => item.task_id === stage.step);
    const outcome = task && task.status !== 'QUEUED' ? task.status : null;
    const label = stage.action === 'REUSE' ? 'Reuse' : 'Run';
    return `<li class="${stage.action.toLowerCase()}"><span class="resume-step">${esc(resumeStepLabel(stage.step))}</span>
      <span class="resume-action ${stage.action.toLowerCase()}">${label}</span>${outcome ? `<span class="resume-outcome ${esc(outcome)}">${esc(outcome === 'SKIPPED' ? 'REUSED' : outcome)}</span>` : ''}
      <small>${esc(stage.reason)}</small></li>`;
  }).join('')}</ol>`;
}

function resumePanelHtml(run) {
  if (state.activeDag?.dag_id !== 'wph_full_pipeline' || !run) return '';
  const resumeOf = run.metadata?.resume_of;
  const resumedBy = run.resumed_by || [];
  const parts = [];
  if (resumeOf) {
    const stages = run.metadata.resume_plan || [];
    parts.push(`<div class="resume-panel resumed"><div class="resume-head"><div><b>Resumed run</b>
      <p>Resumes failed run <button class="link" onclick="openDag('wph_full_pipeline','${esc(resumeOf)}')">${esc(resumeOf)}</button>${(run.metadata.recovery_runs || []).length ? ` · after child retry ${run.metadata.recovery_runs.map((id) => `<button class="link" onclick="openDag('wph_raw_to_stg','${esc(id)}')">${esc(id)}</button>`).join(', ')}` : ''}</p></div></div>
      ${resumeStagesHtml(stages, run)}</div>`);
  }
  if (resumedBy.length) {
    const last = resumedBy[resumedBy.length - 1];
    parts.push(`<div class="resume-panel linked"><b>Recovery</b><p>This failed run is preserved. It was resumed by
      <button class="link" onclick="openDag('wph_full_pipeline','${esc(last.run_id)}')">${esc(last.run_id)}</button> · <span class="resume-outcome ${esc(last.status)}">${esc(last.status)}</span></p></div>`);
  } else if (run.status === 'FAILED') {
    if (resumeState.runId !== run.run_id || resumeState.view !== state.viewVersion) window.setTimeout(() => loadResumeStatus(run.run_id), 0);
    parts.push(resumeFailedHtml(run));
  }
  return parts.join('');
}

function resumeFailedHtml(run) {
  const current = resumeState.runId === run.run_id && resumeState.view === state.viewVersion;
  const data = current ? resumeState.data : null;
  const head = `<div class="resume-head"><div><b>Recovery</b><p>Fix the failed child run (for example “Retry failed” in RAW → STG), then resume this pipeline. Completed, verified stages are reused; model scoring is never triggered.</p></div>
    <div class="resume-buttons"><button class="action" ${resumeState.loading ? 'disabled' : ''} onclick="loadResumeStatus('${esc(run.run_id)}', true)">↻ Re-check</button>
    <button class="primary" ${data?.resumable && !resumeState.starting ? '' : 'disabled'} title="${esc(data?.resumable ? 'Resume from the failed stage as a new linked run' : (data?.reasons || []).join(' ') || 'Checking readiness…')}" onclick="resumePipeline('${esc(run.run_id)}')">${resumeState.starting ? 'Starting…' : (!current || resumeState.loading) ? 'Checking…' : '▶ Resume pipeline'}</button></div></div>`;
  if (!current || resumeState.loading) {
    const seconds = current && resumeState.startedAt ? Math.floor((Date.now() - resumeState.startedAt) / 1000) : 0;
    return `<div class="resume-panel checking">${head}<div class="resume-checking" role="status" aria-live="polite"><span class="resume-spinner" aria-hidden="true"></span>
      <div><b>Checking recovery readiness… <span id="resumeElapsed">${seconds} s</span></b>
      <p>Looking up child retries in the run history, then reading the 18 STG and 18 RAW files from storage to compare checksums. This usually takes about 20 seconds; Resume pipeline is enabled when the check finishes.</p></div></div></div>`;
  }
  if (resumeState.error)
    return `<div class="resume-panel">${head}<p class="resume-reason">Recovery status unavailable: ${esc(resumeState.error)}</p></div>`;
  if (!data) return `<div class="resume-panel">${head}</div>`;
  const recovery = data.recovery_runs.length
    ? data.recovery_runs.map((item) => `<li><button class="link" onclick="openDag('${esc(item.dag_id)}','${esc(item.run_id)}')">${esc(item.run_id)}</button> <span class="resume-outcome ${esc(item.status)}">${esc(item.status)}</span> <small>${esc(fmtDate(item.finished_at || item.started_at))}</small></li>`).join('')
    : '<li class="muted">No child retry recorded yet.</li>';
  const batch = data.stg_batch
    ? `<span class="resume-outcome ${data.stg_batch.complete ? 'SUCCESS' : 'FAILED'}">${esc(data.stg_batch.verified_files)}/${esc(data.stg_batch.required_files)} files verified</span>`
    : '<span class="muted">Not checked</span>';
  return `<div class="resume-panel ${data.resumable ? 'ready' : ''}">${head}
    <div class="resume-grid"><div><h4>Failed stage</h4><p>${esc(resumeStepLabel(data.failed_step))}</p></div>
    <div><h4>Child recovery attempts</h4><ul class="resume-list">${recovery}</ul></div>
    <div><h4>STG batch readiness</h4><p>${batch}</p><small class="resume-check-note">${data.stg_batch ? (data.stg_batch.storage_checked ? `Checksums verified on storage in ${esc((data.stg_batch.check_ms / 1000).toFixed(1))} s` : 'Answered from the run history; no storage read needed') : ''}</small></div></div>
    <h4>Resume plan</h4>${resumeStagesHtml(data.stages)}
    ${data.reasons.length ? `<p class="resume-reason"><b>Not ready:</b> ${esc(data.reasons.join(' '))}</p>` : '<p class="resume-ready">Ready to resume: STG batch verified and the failed stage was recovered.</p>'}</div>`;
}
