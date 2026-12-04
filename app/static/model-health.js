// Model Health & Lifecycle Monitoring (ML Observability). Display only: every value comes from /api/ml-observability
// (`active.validation`, `active.cohort_feature_quality`, `model_health`). Thresholds are proposed policies; nothing here
// retrains or changes scoring.
const mhDate = value => {
  if (!value) return '—';
  const [y, m, d] = String(value).slice(0, 10).split('-').map(Number);
  return `${String(d).padStart(2, '0')} ${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][m - 1]} ${y}`;
};
const mhPct = value => value == null ? '—' : (value * 100).toFixed(1) + '%';
const mhIcon = paths => `<svg class="mh-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
const MH_ICONS = {
  shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  database: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/>',
  chart: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="m19 9-5 5-4-4-3 3"/>',
  target: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
  refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
};

function mlModelHealth(health, model, active) {
  if (!health) return '';
  return `<section class="panel ml-card mh" aria-labelledby="mhTitle">
    <div class="ml-head"><h3 id="mhTitle">Model Health &amp; Lifecycle Monitoring</h3></div>
    ${active && active.status === 'VERIFIED' ? mhOperational(active, model) : ''}
    ${health.feature_drift ? `<div class="mh-overview"><h4>Monitoring Overview</h4>${mhRows(health)}${mhOutcomes(health.performance, health.policy || {}, model)}</div>
    ${mhDetails(health, model, active)}` : `<p class="ml-note">${esc((health.reasons || []).join(' '))}</p>`}
  </section>`;
}

// Operational health = the snapshot's validation checks plus model-input completeness (same checks as before).
function mhOperational(active, model) {
  const checks = active.validation || [], passed = checks.filter(c => c.status === 'PASSED').length;
  const fq = active.cohort_feature_quality;
  const inputsOk = fq && fq.features_present === fq.features_checked && fq.missing_cells === 0 && fq.non_finite_cells === 0;
  const healthy = checks.length > 0 && passed === checks.length && inputsOk;
  const failed = checks.filter(c => c.status !== 'PASSED').map(c => c.name);
  if (!inputsOk) failed.push('Model inputs incomplete');
  const message = healthy ? `All ${checks.length} operational validation checks passed.` : `Attention needed: ${failed.join('; ')}.`;
  const tile = (label, value) => `<div><small>${label}</small><strong>${value}</strong></div>`;
  return `<div class="mh-ops ${healthy ? 'ok' : 'bad'}">
    <div class="mh-ops-head"><span class="mh-badge">${mhIcon(healthy ? MH_ICONS.shield : MH_ICONS.alert)}</span>
      <div><small>Operational health</small><strong>${healthy ? 'Healthy' : 'Attention needed'}</strong><p>${esc(message)}</p></div></div>
    <div class="mh-ops-tiles">${tile('Model Version', esc((model.model_version || '').replace('Random Forest', 'RF')))}
      ${tile('Features', fq ? `${fq.features_present}/${fq.features_checked}` : '—')}${tile('Validation', `${passed}/${checks.length}`)}</div></div>`;
}

function mhRows(health) {
  const pred = health.prediction_drift || {}, perf = health.performance || {};
  const predState = pred.psi == null ? ['Next monthly review', 'pending']
    : [`PSI ${pred.psi.toFixed(3)} · ${pred.status === 'STABLE' ? 'Stable' : pred.status === 'MONITOR' ? 'Monitor' : 'Investigate'}`, pred.status === 'STABLE' ? 'ok' : 'warn'];
  const perfState = perf.status === 'PENDING_OUTCOMES' ? ['Collecting outcomes', 'pending']
    : perf.metrics ? [perf.status === 'STABLE' ? 'Within tolerance' : perf.status === 'MONITOR' ? 'Monitor' : 'Review', perf.status === 'STABLE' ? 'ok' : perf.status === 'MONITOR' ? 'warn' : 'bad']
    : ['Not evaluated', 'pending'];
  const retrain = { HEALTHY: ['Not needed', 'ok'], MONITOR: ['Monitor', 'warn'], REVIEW_FOR_RETRAINING: ['Review for retraining', 'bad'] }[health.status] || ['Pending evaluation', 'pending'];
  const rows = [
    ['database', 'Feature Drift', ['Baseline required', 'pending'], health.feature_drift?.reason],
    ['chart', 'Prediction Drift', predState, pred.reason || (pred.baseline ? `Baseline ${mhDate(pred.baseline.score_as_of_date)} vs current ${mhDate(pred.current?.score_as_of_date)}` : '')],
    ['target', 'Model Performance', perfState, perf.reason || ''],
    ['refresh', 'Retraining', retrain, (health.reasons || []).join(' ')],
  ];
  return `<ul class="mh-rows">${rows.map(([icon, label, [state, tone], tip]) =>
    `<li title="${esc(tip || '')}">${mhIcon(MH_ICONS[icon])}<span>${label}</span><b class="mh-state ${tone}">${esc(state)}</b></li>`).join('')}</ul>`;
}

function mhOutcomes(perf, policy, model) {
  if (!perf || perf.pets == null) return '';
  const share = perf.resolved_share || 0, target = policy.min_matured_share ?? 0.8;
  const tile = (label, value, tone = '') => `<div class="${tone}"><small>${label}</small><strong>${mlN(value)}</strong></div>`;
  const metrics = perf.metrics ? (() => {
    const test = (model.holdout || []).find(h => h.split === 'test') || {};
    return `<div class="mh-tiles four">${[['PR-AUC', 'pr_auc'], ['Precision', 'precision'], ['Recall', 'recall'], ['F1', 'f1']].map(([label, key]) =>
      `<div><small>${label}</small><strong>${mhPct(perf.metrics[key])}</strong><em>Historical test ${mhPct(test[key])}</em></div>`).join('')}</div>`;
  })() : '';
  return `<div class="mh-outcomes"><div class="mh-outcomes-head"><span>Outcome Tracking</span><b>${mhPct(share)}</b></div>
    <div class="mh-progress" role="img" aria-label="${mhPct(share)} of outcomes resolved; evaluation target ${Math.round(target * 100)}%">
      <i style="width:${(share * 100).toFixed(1)}%"></i><s style="left:${(target * 100).toFixed(0)}%" title="Evaluation target ${Math.round(target * 100)}%"></s></div>
    <p>${mlN(perf.resolved)} of ${mlN(perf.pets)} outcomes resolved · Evaluation target ${Math.round(target * 100)}%${perf.matured_share_guaranteed_by && share < target ? ` · reached by ${mhDate(perf.matured_share_guaranteed_by)} at the latest` : ''}</p>
    <div class="mh-tiles">${tile('Returned', perf.negative, 'ok')}${tile('Non-return', perf.positive)}${tile('Pending', perf.pending, 'pending')}</div>${metrics}</div>`;
}

function mhDetails(health, model, active) {
  const policy = health.policy || {}, pred = health.prediction_drift || {}, perf = health.performance || {}, data = health.labeled_data || {};
  const d = perf.definition || {};
  const row = (k, v) => v ? `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>` : '';
  const test = (model.holdout || []).find(h => h.split === 'test');
  const criteria = [
    ['Feature distribution changes', `PSI vs training reference · ≥ ${policy.psi_monitor} monitor · ≥ ${policy.psi_investigate} investigate`, 'Not evaluated'],
    ['Risk score distribution changes', `PSI vs verified baseline snapshot · same bands`, pred.psi == null ? 'Not evaluated' : `PSI ${pred.psi.toFixed(3)}`],
    ['Actual model performance declines', `PR-AUC or F1 below historical test by ≥ ${policy.performance_monitor_drop} monitor · ≥ ${policy.performance_review_drop} review`,
      perf.status === 'PENDING_OUTCOMES' ? 'Pending outcomes' : perf.metrics ? (perf.status === 'STABLE' ? 'Within tolerance' : perf.status) : 'Not evaluated'],
    ['Sufficient new labeled data', `${data.rule || ''}${data.training_observations ? ` (${mlN(data.training_observations)})` : ''}`,
      data.resolved_new_labels == null ? 'Not evaluated' : `${mlN(data.resolved_new_labels)} / ${mlN(data.training_observations)}`],
  ];
  return `<details class="mh-details"><summary>${mhIcon(MH_ICONS.file)}<span>Monitoring Policy &amp; Technical Details</span></summary>
    <div class="mh-details-body">
      <h5>Retraining decision criteria</h5>
      <table><thead><tr><th>Criterion</th><th>Proposed policy</th><th>Current evidence</th></tr></thead>
        <tbody>${criteria.map(([a, b, c]) => `<tr><th scope="row">${a}</th><td>${b}</td><td>${esc(c)}</td></tr>`).join('')}</tbody></table>
      <p class="ml-note">${esc(policy.note || '')}</p>
      <h5>Evaluation evidence</h5>
      <dl>${row('Retraining status', (health.reasons || []).join(' '))}
        ${row('Feature drift', health.feature_drift?.reason)}
        ${row('Prediction baseline', pred.baseline ? `${mhDate(pred.baseline.score_as_of_date)} snapshot · ${mlN(pred.baseline.pets)} pets (${pred.baseline.rule || ''})` : 'No verified baseline')}
        ${row('Prediction current', pred.current ? `${mhDate(pred.current.score_as_of_date)} snapshot · ${mlN(pred.current.pets)} pets` : '')}
        ${row('Prediction drift', pred.reason || (pred.psi != null ? `PSI ${pred.psi.toFixed(4)}` : ''))}
        ${row('Evaluation period', perf.cutoff ? `Scored ${mhDate(perf.cutoff)} → outcomes through ${mhDate(perf.coverage)}` : '')}
        ${row('Sample size', perf.pets != null ? `${mlN(perf.resolved)} of ${mlN(perf.pets)} resolved · ${mlN(perf.pending)} pending` : '')}
        ${row('Performance', perf.reason)}
        ${row('Model artifact', `${model.model_version} · SHA-256 ${(model.artifact_sha256 || '').slice(0, 12)}… · frozen`)}
        ${row('Historical test', test ? `PR-AUC ${mhPct(test.pr_auc)} · Precision ${mhPct(test.precision)} · Recall ${mhPct(test.recall)} · F1 ${mhPct(test.f1)} · ${mlN(test.observations)} pet-anchors` : '')}</dl>
      <h5>Outcome definition</h5>
      <dl>${row('Target', d.name)}${row('Qualifying visit', d.qualifying_visit)}${row('Eligibility', d.eligibility)}${row('Threshold', d.threshold)}
        ${row('Negative', d.negative)}${row('Positive', d.positive)}${row('Censored', d.censored)}${row('Training scope', d.training_scope)}
        ${row('Integrity check', perf.integrity)}${row('Sources', (d.sources || []).join(' · '))}</dl>
      ${active && active.status === 'VERIFIED' && typeof mlHealthPills === 'function' ? `<h5>Operational validation checks</h5>${mlHealthPills(active, model)}` : ''}
    </div></details>`;
}
