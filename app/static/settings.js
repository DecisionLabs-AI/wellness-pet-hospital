// Pipeline Settings (Data Operations › Settings): Processing Mode + "Apply to DAGs" scope stored on the server
// (/api/settings). Effective mode per DAG = Force only if Force is selected AND the DAG is checked, else Incremental
// (computed by the server: data.effective). Shown beside Run DAG; each run records the mode it was queued with.
const settingsState = { data: null, draft: null, scope: null, saving: false, loading: false, error: null };
const MODE_TEXT = {
  INCREMENTAL: { name: 'Incremental Processing', short: 'Incremental', detail: 'Skip verified, unchanged files.' },
  FORCE_REPROCESS: { name: 'Force Reprocess', short: 'Force Reprocess', detail: 'Reprocess even when nothing changed (files, warehouse rows, CRM queue). All checks still apply.' },
};
// The four operational DAGs (wph_pet_model_score is excluded and never re-scored by this setting).
const MODE_DAGS = ['wph_full_pipeline', 'wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops'];
const SETTINGS_ICON = {
  INCREMENTAL: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/></svg>',
  FORCE_REPROCESS: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>',
};

async function loadSettings(render = true) {
  const before = settingsState.data?.processing_mode, beforeScope = settingsState.data?.apply_to_dags;
  settingsState.loading = true;
  try {
    settingsState.data = await api('/api/settings');
    // Keep an unsaved selection made while this refresh was in flight.
    if (!settingsState.draft || (settingsState.draft === before && !scopeChanged(beforeScope))) {
      settingsState.draft = settingsState.data.processing_mode;
      settingsState.scope = [...settingsState.data.apply_to_dags];
    }
    settingsState.error = null;
  } catch (error) {
    settingsState.error = error.message;
  } finally {
    settingsState.loading = false;
  }
  if (render) renderSettings();
  if (state.currentPage === 'detail' && typeof renderDetail === 'function' && MODE_DAGS.includes(state.activeDag?.dag_id)) renderDetail();
}

function scopeChanged(saved = settingsState.data?.apply_to_dags) {
  const a = [...(settingsState.scope || [])].sort().join(), b = [...(saved || [])].sort().join();
  return a !== b;
}

function modeChipHtml(dagId) {
  if (!MODE_DAGS.includes(dagId)) return '';
  const mode = settingsState.data?.effective?.[dagId];
  if (!mode) return '';
  return `<button class="mode-chip ${mode === 'FORCE_REPROCESS' ? 'force' : ''}" title="Effective processing mode for the next ${esc(dagId)} run · change it in Settings" onclick="showPage('settings')">Mode: <b>${esc(MODE_TEXT[mode].short)}</b></button>`;
}

function runModeHtml(run) {
  const mode = run?.metadata?.processing_mode;
  if (!mode || !MODE_TEXT[mode]) return '';
  return `<p class="run-mode-note">Processing mode for this run: <span class="mode-chip static ${mode === 'FORCE_REPROCESS' ? 'force' : ''}">${esc(MODE_TEXT[mode].name)}</span> · captured when the run was queued${run.metadata.processing_mode_note ? ` · ${esc(run.metadata.processing_mode_note)}` : ''}</p>`;
}

function runModeCell(run) {
  const mode = run?.metadata?.processing_mode;
  return mode && MODE_TEXT[mode] ? `<span class="mode-chip static ${mode === 'FORCE_REPROCESS' ? 'force' : ''}">${esc(MODE_TEXT[mode].short)}</span>` : '<span class="muted">—</span>';
}

function selectMode(mode) {
  settingsState.draft = mode;
  renderSettings();
}

function toggleScope(dag, checked) {
  const scope = new Set(settingsState.scope || []);
  if (checked) scope.add(dag); else scope.delete(dag);
  settingsState.scope = MODE_DAGS.filter((d) => scope.has(d));
  renderSettings();
}

function setAllScope(all) {
  settingsState.scope = all ? [...MODE_DAGS] : [];
  renderSettings();
}

async function saveSettings() {
  if (settingsState.saving || (settingsState.draft === settingsState.data?.processing_mode && !scopeChanged())) return;
  settingsState.saving = true;
  renderSettings();
  try {
    settingsState.data = await api('/api/settings', { method: 'PUT', body: JSON.stringify({ processing_mode: settingsState.draft, apply_to_dags: settingsState.scope }) });
    settingsState.draft = settingsState.data.processing_mode;
    settingsState.scope = [...settingsState.data.apply_to_dags];
    toast(`Settings saved: ${MODE_DAGS.map((d) => `${d} → ${MODE_TEXT[settingsState.data.effective[d]].short}`).join(' · ')} · applies to subsequent runs`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    settingsState.saving = false;
    renderSettings();
  }
}

function renderSettings() {
  const root = $('settingsContent');
  if (!root) return;
  if (settingsState.error && !settingsState.data) { root.innerHTML = `<p class="muted">Settings unavailable: ${esc(settingsState.error)}</p>`; return; }
  if (!settingsState.data) { root.innerHTML = '<p class="muted">Loading settings…</p>'; return; }
  const current = settingsState.data.processing_mode, draft = settingsState.draft;
  const options = Object.keys(MODE_TEXT).map((mode) => `<button type="button" role="radio" aria-checked="${draft === mode}" class="mode-option ${draft === mode ? 'selected' : ''}" onclick="selectMode('${mode}')">
      <span class="mode-icon">${SETTINGS_ICON[mode]}</span><span class="mode-text"><b>${esc(MODE_TEXT[mode].name)}${mode === 'INCREMENTAL' ? ' <small>(default)</small>' : ''}</b><small>${esc(MODE_TEXT[mode].detail)}</small></span>
      <span class="mode-radio" aria-hidden="true"></span></button>`).join('');
  const scope = settingsState.scope || [], changed = draft !== current || scopeChanged();
  const effective = settingsState.data.effective || {};
  const allChecked = scope.length === MODE_DAGS.length;
  const dagNote = {
    wph_full_pipeline: 'Passes its mode to all child DAGs (RAW → STG, STG → PostgreSQL, CRM Daily Ops)',
    wph_raw_to_stg: 'Standalone · Force: revalidate and rewrite files even if the checksum is unchanged',
    wph_stg_to_postgres: 'Standalone · Force: re-upsert every row of the load date (keyed, one atomic transaction)',
    wph_crm_daily_ops: 'Standalone · Force: recompute and republish the queue from verified data + existing scores',
  };
  root.innerHTML = `<div class="settings-card">
    <h3>Processing Mode</h3>
    <div class="mode-options" role="radiogroup" aria-label="Processing mode">${options}</div>
    <hr>
    <div class="apply-head"><h3>Apply to DAGs</h3><button type="button" class="link-button" onclick="setAllScope(${!allChecked})">${allChecked ? 'Deselect all' : 'Select all'}</button></div>
    <div class="apply-dags" role="group" aria-label="Apply to DAGs">${MODE_DAGS.map((dag) => `<label class="apply-dag"><input type="checkbox" ${scope.includes(dag) ? 'checked' : ''} onchange="toggleScope('${dag}', this.checked)">
      <span><b>${esc(dag)}</b><small>${esc(dagNote[dag])} · saved: ${esc(MODE_TEXT[effective[dag] || 'INCREMENTAL'].short)}</small></span></label>`).join('')}</div>
    <p class="settings-meta">${scope.length} of ${MODE_DAGS.length} DAGs selected. Unselected DAGs use Incremental Processing.${draft === 'INCREMENTAL' ? ' With Incremental selected, every DAG uses Incremental; the selection is kept for Force Reprocess.' : ''}</p>
    <p class="settings-meta">${settingsState.data.updated_at ? `Last changed by ${esc(settingsState.data.updated_by || '—')} on ${esc(fmtDate(settingsState.data.updated_at))}` : 'Default settings (never changed)'}</p>
    <hr>
    <p class="settings-foot">Applies to runs queued after saving; running and queued runs keep the mode they were queued with. Force Reprocess only turns off "unchanged, skip it" shortcuts: file validation, the 18-file STG batch gate, keyed upsert, atomic commits, reconciliation, CRM window checks and RBAC always apply. Model scoring (wph_pet_model_score) is not affected. Resume Pipeline reuses the verified STG batch and does not re-run RAW → STG.</p>
    <div class="settings-actions">${changed ? '<span class="muted">Unsaved changes</span>' : ''}
      <button class="primary" ${changed && !settingsState.saving ? '' : 'disabled'} onclick="saveSettings()">${settingsState.saving ? 'Saving…' : 'Save Settings'}</button></div>
  </div>`;
}

loadSettings(false);
