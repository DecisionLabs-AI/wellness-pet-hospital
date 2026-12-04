// ML Observability dashboard: Random Forest V4 for Sukhumvit. All values come from /api/ml-observability.
let observabilityRequest = 0;
const mlN = value => value == null ? '—' : Number(value).toLocaleString();
const mlPct = (value, digits = 1) => value == null ? '—' : (value * 100).toFixed(digits) + '%';
const PRIORITY_MEANING = { P1: 'High risk · high value', P2: 'High risk · lower value', P3: 'Lower risk · high value', P4: 'Lower risk · lower value' };
const PRIORITY_COLOR = { P1: 'var(--ml-p1)', P2: 'var(--ml-p2)', P3: 'var(--ml-p3)', P4: 'var(--ml-p4)' };

async function loadObservability() {
  const requestId = ++observabilityRequest;
  const panel = $('observabilityContent');
  panel.textContent = 'Reading the model and verified snapshots…';
  try {
    const data = await api('/api/ml-observability');
    if (requestId !== observabilityRequest) return;
    $('mlHeaderChips').innerHTML = mlHeaderChips(data);
    panel.innerHTML = renderMlObservability(data);
    mlTooltipInit(panel);
  } catch (error) {
    if (requestId === observabilityRequest) panel.textContent = 'ML observability unavailable: ' + error.message + ' · Refresh to retry.';
  }
}

function mlHeaderChips({ model, active }) {
  const ok = active.status === 'VERIFIED';
  return `<span class="ml-chip">${esc(model.model_version)}</span>
    <span class="ml-chip">Score as of ${esc(active.score_as_of_date ?? '—')}${active.score_month ? ' · ' + esc(active.score_month) : ''}</span>
    <span class="ml-chip ${ok ? 'ok' : 'bad'}">● ${ok ? 'Verified' : esc(active.status.replaceAll('_', ' '))}</span>`;
}

function renderMlObservability(data) {
  const { model, active, history } = data;
  if (active.status !== 'VERIFIED') {
    return `<section class="panel ml-card"><h3>No verified scoring snapshot</h3><p class="muted">${esc(active.reason || 'Run wph_pet_model_score to publish one.')}</p></section>${mlHistory(history)}${mlTechnical(data)}`;
  }
  const sk = active.distribution.cohorts.sukhumvit;
  return `${mlKpis(active, sk)}${mlEvaluation(model)}
    <div class="ml-charts">${mlPriorityChart(sk)}${mlHistogram(active.distribution, sk, model.policy)}${mlHighRisk(sk, model.policy)}</div>
    ${typeof mlModelHealth === 'function' ? mlModelHealth(data.model_health, model, active) : mlHealth(active, model)}${mlHistory(history)}${mlTechnical(data)}`;
}

function mlKpis(active, sk) {
  const checks = active.validation, passed = checks.filter(c => c.status === 'PASSED').length;
  const fq = active.cohort_feature_quality, allPassed = passed === checks.length;
  const share = sk.pets ? sk.at_or_above_policy_threshold / sk.pets : null;
  const cards = [
    ['Sukhumvit scored pets', mlN(sk.pets), `Score as of ${esc(active.score_as_of_date)}`, ''],
    ['High-risk pets', mlN(sk.at_or_above_policy_threshold), `${mlPct(share)} of Sukhumvit pets`, ''],
    ['Feature completeness', fq ? mlPct(fq.completeness) : '—', fq ? `${fq.features_present}/${fq.features_checked} features · ${mlN(fq.missing_cells + fq.non_finite_cells)} missing` : '', fq && fq.completeness === 1 ? 'ok' : 'warn'],
    ['Validation', `${passed}/${checks.length}`, allPassed ? 'All checks passed' : 'Review technical evidence', allPassed ? 'ok' : 'bad'],
  ];
  return `<div class="ml-kpis">${cards.map(([label, value, note, state]) => `<div class="panel ml-kpi ${state}"><small>${label}</small><strong>${value}</strong><span>${note}</span></div>`).join('')}</div>`;
}

function mlEvaluation(model) {
  const byName = Object.fromEntries(model.holdout.map(h => [h.split, h]));
  const test = byName.test, validation = byName.validation;
  const head = `<div class="ml-head"><h3>Model evaluation</h3><span class="ml-scope hist">Historical holdout · not current scoring</span>
    <small>${test ? `Test set ${mlN(test.observations)} pets · classification threshold ${test.threshold.toFixed(3)}` : ''}${model.holdout_matches_artifact ? '' : ' · ⚠ does not match model file'}</small></div>`;
  if (!test) return `<section class="panel ml-card">${head}<p class="muted">No saved evaluation found.</p></section>`;
  const metrics = [['PR-AUC', 'pr_auc'], ['Precision', 'precision'], ['Recall', 'recall'], ['F1', 'f1']];
  return `<section class="panel ml-card">${head}<div class="ml-eval">${metrics.map(([label, key]) => `<div class="ml-metric" data-tip="${esc(label)} · test ${mlPct(test[key])}${validation ? '\nValidation ' + mlPct(validation[key]) : ''}" tabindex="0">
      <small>${label}</small><strong>${mlPct(test[key])}</strong>
      <div class="ml-meter" role="img" aria-label="${label} ${mlPct(test[key])}"><i style="width:${(test[key] * 100).toFixed(1)}%"></i></div>
      <span>${validation ? 'Validation ' + mlPct(validation[key]) : ''}</span></div>`).join('')}</div></section>`;
}

function mlPriorityChart(sk) {
  const groups = ['P1', 'P2', 'P3', 'P4'], max = Math.max(1, ...groups.map(g => sk.priority_counts[g]));
  const rows = groups.map(g => {
    const count = sk.priority_counts[g], share = sk.pets ? count / sk.pets : 0;
    return `<div class="ml-bar-row" data-tip="${g} · ${esc(PRIORITY_MEANING[g])}\n${mlN(count)} pets · ${mlPct(share)} of Sukhumvit" tabindex="0">
      <b>${g}</b><div class="ml-bar-track"><i style="width:${(count / max * 100).toFixed(1)}%;background:${PRIORITY_COLOR[g]}"></i></div><span>${mlN(count)} <small>${mlPct(share)}</small></span></div>`;
  }).join('');
  return `<section class="panel ml-card"><div class="ml-head"><h3>Priority distribution</h3><span class="ml-scope">Sukhumvit</span></div>${rows}
    <p class="ml-note">P1 high risk × high value → P4 lower risk × lower value</p></section>`;
}

function mlNiceMax(max) {
  const step = max > 200 ? 100 : max > 100 ? 50 : max > 40 ? 20 : max > 10 ? 10 : 2;
  return Math.max(step, Math.ceil(max / step) * step);
}

function mlHistogram(distribution, sk, policy) {
  const W = 440, H = 214, left = 36, right = 10, top = 26, bottom = 30, pw = W - left - right, ph = H - top - bottom;
  const counts = sk.histogram, top_ = mlNiceMax(Math.max(...counts)), slot = pw / counts.length, barW = Math.min(24, slot - 2);
  const y = v => top + ph - (v / top_) * ph, cut = left + policy.high_risk_threshold * pw, peak = counts.indexOf(Math.max(...counts));
  const grid = [0, top_ / 2, top_].map(v => `<line x1="${left}" x2="${W - right}" y1="${y(v)}" y2="${y(v)}" class="ml-grid" stroke="#e3eeec"/><text x="${left - 6}" y="${y(v) + 4}" text-anchor="end" class="ml-axis" fill="#708491" font-size="10">${mlN(v)}</text>`).join('');
  const xs = [0, 0.2, 0.4, 0.6, 0.8, 1].map(v => `<text x="${left + v * pw}" y="${H - 10}" text-anchor="middle" class="ml-axis" fill="#708491" font-size="10">${v.toFixed(1)}</text>`).join('');
  const cols = counts.map((count, i) => {
    const x = left + i * slot + (slot - barW) / 2, h = (count / top_) * ph, b = top + ph, bin = distribution.bins[i];
    const bar = count ? (h >= 6 ? `<path class="ml-col-bar" fill="#0f9187" d="M${x},${b}V${b - h + 4}Q${x},${b - h} ${x + 4},${b - h}H${x + barW - 4}Q${x + barW},${b - h} ${x + barW},${b - h + 4}V${b}Z"/>` : `<rect class="ml-col-bar" fill="#0f9187" x="${x}" y="${b - h}" width="${barW}" height="${h}"/>`) : '';
    return `<g class="ml-col" data-tip="Risk ${bin.low.toFixed(1)}–${bin.high.toFixed(1)}\n${mlN(count)} Sukhumvit pets" tabindex="0"><rect x="${left + i * slot}" y="${top}" width="${slot}" height="${ph}" fill="transparent"/>${bar}</g>`;
  }).join('');
  const label = `<text x="${left + peak * slot + slot / 2}" y="${y(counts[peak]) - 5}" text-anchor="middle" class="ml-peak" fill="#173651" font-size="11" font-weight="700">${mlN(counts[peak])}</text>`;
  return `<section class="panel ml-card"><div class="ml-head"><h3>Risk score distribution</h3><span class="ml-scope">Sukhumvit</span></div>
    <svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:100%;height:auto;display:block" role="img" aria-label="Histogram of predicted non-return risk for ${mlN(sk.pets)} Sukhumvit pets; high-risk cut-off ${policy.high_risk_threshold.toFixed(3)}">
      ${grid}<rect x="${cut}" y="${top}" width="${W - right - cut}" height="${ph}" class="ml-zone" fill="#173651" fill-opacity="0.07"/>${cols}${label}
      <line x1="${cut}" x2="${cut}" y1="${top - 6}" y2="${top + ph}" class="ml-cut" stroke="#173651" stroke-width="1.5"/><text x="${cut + 5}" y="${top - 10}" class="ml-cut-label" fill="#173651" font-size="10" font-weight="700">High-risk ≥ ${policy.high_risk_threshold.toFixed(3)}</text>${xs}</svg></section>`;
}

function mlHighRisk(sk, policy) {
  const high = sk.at_or_above_policy_threshold, share = sk.pets ? high / sk.pets : 0;
  return `<section class="panel ml-card"><div class="ml-head"><h3>High-risk proportion</h3><span class="ml-scope">Sukhumvit</span></div>
    <div class="ml-ratio" data-tip="${mlN(high)} of ${mlN(sk.pets)} Sukhumvit pets\nrisk ≥ ${policy.high_risk_threshold.toFixed(3)}" tabindex="0"><strong>${mlPct(share)}</strong>
    <div class="ml-meter big" role="img" aria-label="${mlPct(share)} of Sukhumvit pets are high-risk"><i style="width:${(share * 100).toFixed(1)}%"></i></div></div>
    <p class="ml-note"><b>${mlN(high)}</b> of ${mlN(sk.pets)} pets · ${mlN(sk.pets - high)} below the cut-off</p></section>`;
}

function mlHealthItems(active, model) {
  const check = name => active.validation.find(c => c.name.startsWith(name));
  const fq = active.cohort_feature_quality;
  const pill = (ok, label, detail) => `<li class="ml-pill ${ok ? 'ok' : 'bad'}" title="${esc(detail || '')}"><span aria-hidden="true">${ok ? '✓' : '✕'}</span>${esc(label)}<em class="sr">${ok ? ' passed' : ' failed'}</em></li>`;
  return [
    pill(fq && fq.features_present === fq.features_checked, `Features ${fq ? fq.features_present + '/' + fq.features_checked : '—'}`, 'Model input columns present for Sukhumvit pets'),
    pill(fq && fq.missing_cells === 0, `Missing values ${fq ? fq.missing_cells : '—'}`, 'Blank model inputs, Sukhumvit pets'),
    pill(fq && fq.non_finite_cells === 0, `Non-finite ${fq ? fq.non_finite_cells : '—'}`, 'NaN or infinite model inputs, Sukhumvit pets'),
    pill(check('Risk scores')?.status === 'PASSED', 'Scores within 0–1', check('Risk scores')?.detail),
    pill(check('P1–P4')?.status === 'PASSED', 'P1–P4 policy', check('P1–P4')?.detail),
    pill(check('Model file')?.status === 'PASSED', 'Model file unchanged', check('Model file')?.detail),
    pill(check('Source DWH')?.status === 'PASSED', 'Source DWH verified', check('Source DWH')?.detail),
    pill(model.holdout_matches_artifact, 'Evaluation matches model', 'Saved evaluation config and threshold equal the model file'),
  ];
}

function mlHealth(active, model) {
  return `<section class="panel ml-card"><div class="ml-head"><h3>Feature and model health</h3><span class="ml-scope hist">Validation checks</span></div>${mlHealthPills(active, model)}</section>`;
}

// The same checks as a list (also shown inside Model Health & Lifecycle Monitoring → technical details).
function mlHealthPills(active, model) {
  return `<ul class="ml-pills">${mlHealthItems(active, model).join('')}</ul>`;
}

function mlHistory(history) {
  const rows = history.map(h => {
    const s = h.sukhumvit, id = h.snapshot_id.split('__').pop();
    return `<tr><td class="nowrap">${esc(h.score_month)}</td><td class="nowrap">${esc(h.score_as_of_date)}</td><td class="nowrap">${esc(fmtDate(h.scored_at))}</td>
      <td>${s ? mlN(s.pets) : '—'}</td><td>${s ? mlN(s.high_risk) : '—'}</td>
      <td class="nowrap">${s ? ['P1', 'P2', 'P3', 'P4'].map(g => mlN(s.priority_counts[g])).join(' / ') : '—'}</td>
      <td><span class="ml-state ${h.active ? 'active' : ''}">${h.active ? 'Active' : 'Preserved'}</span>${h.files_intact ? '' : ' <span class="ml-state bad">files changed</span>'}</td>
      <td class="nowrap">${esc(id)}</td></tr>`;
  }).join('');
  return `<section class="panel ml-card ml-history"><div class="ml-head"><h3>Monthly scoring history</h3><span class="ml-scope">Sukhumvit</span></div>
    <div class="table-panel"><table><thead><tr><th>Month</th><th>Score as of</th><th>Scored at</th><th>Pets</th><th>High-risk</th><th>P1 / P2 / P3 / P4</th><th>State</th><th>Run</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="8">No verified snapshots yet.</td></tr>'}</tbody></table></div></section>`;
}

function mlTechnical({ model, active, history }) {
  const kv = (k, v) => `<tr><th scope="row">${k}</th><td>${esc(v ?? '—')}</td></tr>`;
  const identity = `<table class="ml-kv"><tbody>${kv('Snapshot ID', active.snapshot_id)}${kv('Model file SHA-256', model.artifact_sha256)}${kv('Scored at', active.scored_at)}${kv('Verified at', active.verified_at)}
    ${kv('Policy version', active.policy_version ?? model.policy.version)}${kv('Source', active.source_destination)}${kv('High-risk cut-off', model.policy.high_risk_threshold)}${kv('High-value cut-off', model.policy.high_value_threshold)}
    ${kv('Model config', JSON.stringify(model.artifact?.config ?? {}))}${kv('Evaluation source', model.holdout_source)}</tbody></table>`;
  if (active.status !== 'VERIFIED') return `<details class="panel ml-tech"><summary>Technical evidence</summary><div class="ml-tech-body">${identity}</div></details>`;
  const validation = active.validation.map(c => `<tr><td>${esc(c.name)}</td><td>${esc(c.status)}</td><td>${esc(c.detail)}</td></tr>`).join('');
  const full = active.feature_quality, all = active.distribution.cohorts.all_scored, sk = active.distribution.cohorts.sukhumvit;
  const reasons = Object.entries(full.ineligible_reasons).map(([k, v]) => `${esc(k.replaceAll('_', ' '))}: ${mlN(v)}`).join(' · ');
  const features = full.features.map(f => f.present ? `<tr><td>${esc(f.feature)}</td><td>${mlN(f.missing)}</td><td>${mlN(f.non_finite)}</td><td>${f.min?.toFixed(2) ?? '—'}</td><td>${f.median?.toFixed(2) ?? '—'}</td><td>${f.max?.toFixed(2) ?? '—'}</td></tr>` : `<tr><td>${esc(f.feature)}</td><td colspan="5">Missing from snapshot</td></tr>`).join('');
  const chartData = `<table><thead><tr><th>Risk range</th><th>Sukhumvit pets</th></tr></thead><tbody>${active.distribution.bins.map((b, i) => `<tr><td>${b.low.toFixed(1)}–${b.high.toFixed(1)}</td><td>${mlN(sk.histogram[i])}</td></tr>`).join('')}</tbody></table>`;
  const priorities = `<table><thead><tr><th>Priority</th><th>Sukhumvit pets</th><th>Full scored batch</th></tr></thead><tbody>${['P1', 'P2', 'P3', 'P4'].map(g => `<tr><td>${g} · ${esc(PRIORITY_MEANING[g])}</td><td>${mlN(sk.priority_counts[g])}</td><td>${mlN(all.priority_counts[g])}</td></tr>`).join('')}</tbody></table>`;
  return `<details class="panel ml-tech"><summary>Technical evidence</summary><div class="ml-tech-body">
    <h4>Identity</h4>${identity}
    <h4>Validation checks (full scored batch, re-derived from snapshot files)</h4><div class="table-panel"><table><thead><tr><th>Check</th><th>Result</th><th>Evidence</th></tr></thead><tbody>${validation}</tbody></table></div>
    <h4>Full-population reconciliation</h4><p class="muted">${mlN(full.eligible_pets)} eligible pets scored before the branch rule; ${mlN(sk.pets)} shown for Sukhumvit. Not scored (ineligible): ${reasons || '—'}. Full-batch risk: median ${all.risk.median.toFixed(3)}, ${mlN(all.at_or_above_policy_threshold)} at or above the cut-off.</p>${priorities}
    <h4>Chart data</h4>${chartData}
    <details><summary>Per-feature values, all eligible pets (${mlN(full.features_checked)} features)</summary><div class="table-panel"><table><thead><tr><th>Feature</th><th>Missing</th><th>Non-finite</th><th>Min</th><th>Median</th><th>Max</th></tr></thead><tbody>${features}</tbody></table></div></details>
  </div></details>`;
}

function mlTooltipInit(root) {
  if (root.dataset.tipReady) return;
  root.dataset.tipReady = '1';
  const tip = document.createElement('div');
  tip.className = 'ml-tip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  document.body.appendChild(tip);
  const place = (el, x, y) => {
    tip.textContent = el.dataset.tip; // untrusted text: never innerHTML
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = Math.min(x + 14, window.innerWidth - box.width - 8) + 'px';
    tip.style.top = Math.max(8, y - box.height - 12) + 'px';
  };
  root.addEventListener('pointermove', event => {
    const el = event.target.closest('[data-tip]');
    if (el) place(el, event.clientX, event.clientY); else tip.hidden = true;
  });
  root.addEventListener('pointerleave', () => { tip.hidden = true; });
  root.addEventListener('focusin', event => {
    const el = event.target.closest('[data-tip]');
    if (el) { const r = el.getBoundingClientRect(); place(el, r.left + r.width / 2, r.top); }
  });
  root.addEventListener('focusout', () => { tip.hidden = true; });
}
