// Model Health & Lifecycle Monitoring: operational health, compact status rows, outcome progress, collapsed details.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = name => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const html = read('index.html');
const context = vm.createContext({
  esc: value => String(value).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`),
  fmtDate: value => String(value), $: () => ({}), api: async () => ({}),
});
vm.runInContext(read('data-quality.js'), context);
vm.runInContext(read('observability.js'), context);
vm.runInContext(read('model-health.js'), context);

const model = { model_version: 'Random Forest V4', artifact_sha256: '5f09bfd93237b7' + 'a'.repeat(50),
  holdout: [{ split: 'test', pr_auc: 0.775, precision: 0.605, recall: 0.894, f1: 0.722, observations: 1417 }] };
const policy = { psi_monitor: 0.1, psi_investigate: 0.2, performance_monitor_drop: 0.05, performance_review_drop: 0.1,
  min_matured_share: 0.8, min_matured_pets: 100, note: 'Proposed policy, not validated. Retraining is a manual decision; nothing is triggered automatically.' };
const pending = {
  status: 'INSUFFICIENT_EVIDENCE', reasons: ['Awaiting matured prediction outcomes.'], policy,
  feature_drift: { status: 'NOT_EVALUATED', reason: 'Training reference distribution not available.' },
  prediction_drift: { status: 'NOT_EVALUATED', psi: null, reason: 'Baseline and current snapshots are both from 2026-11.',
    baseline: { snapshot_id: 'b', score_as_of_date: '2026-11-09', pets: 1114 }, current: { snapshot_id: 'c', score_as_of_date: '2026-11-10', pets: 1123 } },
  performance: { status: 'PENDING_OUTCOMES', cutoff: '2026-11-10', coverage: '2026-11-27', pets: 1123, resolved: 376, negative: 238, positive: 138,
    pending: 747, resolved_share: 0.3348, matured_share_guaranteed_by: '2027-02-20', metrics: null,
    integrity: 'Warehouse reproduces the snapshot\'s 25,451 qualifying visits at the cutoff',
    definition: { name: 'V3.1', qualifying_visit: 'q', eligibility: 'e', threshold: 't', negative: 'n', positive: 'p', censored: 'c', training_scope: 's', sources: ['a.md'] } },
  labeled_data: { resolved_new_labels: 376, training_observations: 1656, status: 'INSUFFICIENT', rule: 'Proposed: at least as many new resolved labels as the training set' },
  model: { version: 'Random Forest V4', artifact_sha256: '5f09bfd93237b7' + 'a'.repeat(50) },
};

const checks = Array.from({ length: 8 }, (_, i) => ({ name: ['Candidate Pets', 'Every eligible', 'Sukhumvit cohort', 'One row', 'Risk scores are finite', 'P1–P4 follow', 'Model file matches', 'Source DWH snapshot'][i], status: 'PASSED', detail: 'd' }));
const active = { status: 'VERIFIED', validation: checks,
  cohort_feature_quality: { pets: 396, features_checked: 20, features_present: 20, missing_cells: 0, non_finite_cells: 0, completeness: 1 } };
model.holdout_matches_artifact = true;

// Full-page payload (same shape as tests/observability-ui.test.cjs).
const bins = Array.from({ length: 10 }, (_, i) => ({ low: i / 10, high: (i + 1) / 10 }));
const cohort = (pets, counts, histogram, high) => ({ pets, priority_counts: counts, histogram, at_or_above_policy_threshold: high, risk: { min: 0.2, median: 0.5, mean: 0.5, max: 0.9 } });
const pagePayload = {
  model: { model_version: 'Random Forest V4', artifact_sha256: 'a'.repeat(64), holdout_matches_artifact: true, holdout_source: 'model_comparison.csv',
    artifact: { config: { max_depth: 4 } }, policy: { version: 'v5', high_risk_threshold: 0.6957, high_value_threshold: 13625 },
    holdout: [{ split: 'test', pr_auc: 0.775, precision: 0.605, recall: 0.894, f1: 0.722, observations: 1417, positives: 762, threshold: 0.363 },
              { split: 'validation', pr_auc: 0.791, precision: 0.622, recall: 0.88, f1: 0.729, observations: 1103, positives: 573, threshold: 0.363 }] },
  active: { status: 'VERIFIED', snapshot_id: 'wph__2026-11-10__abc', score_as_of_date: '2026-11-10', score_month: '2026-11', scored_at: 't', verified_at: 'v',
    validation: [{ name: 'Risk scores are finite and within 0–1', status: 'PASSED', detail: 'ok' }, { name: 'Candidate Pets = eligible + ineligible', status: 'PASSED', detail: '6,931 = 1,123 + 5,808' }],
    cohort_feature_quality: { pets: 396, features_checked: 20, features_present: 20, missing_cells: 0, non_finite_cells: 0, completeness: 1 },
    feature_quality: { features_present: 20, features_checked: 20, eligible_pets: 1123, missing_cells: 0, non_finite_cells: 0, ineligible_reasons: { a_b: 5808 }, features: [] },
    distribution: { bins, cohorts: {
      sukhumvit: cohort(396, { P1: 20, P2: 36, P3: 102, P4: 238 }, [0, 0, 27, 29, 108, 123, 55, 36, 18, 0], 56),
      all_scored: cohort(1123, { P1: 44, P2: 108, P3: 269, P4: 702 }, [0, 0, 78, 82, 321, 334, 159, 92, 57, 0], 152) } } },
  history: [{ score_month: '2026-11', score_as_of_date: '2026-11-10', snapshot_id: 'wph__2026-11-10__abc', scored_at: 't', files_intact: true, active: true,
    sukhumvit: { pets: 396, high_risk: 56, priority_counts: { P1: 20, P2: 36, P3: 102, P4: 238 } } }],
};

test('assets are loaded and versioned after the ML page scripts', () => {
  assert.match(html, /model-health\.css\?v=20261127-life3/);
  assert.ok(html.indexOf('observability.js?v=20261127-life1') < html.indexOf('model-health.js?v=20261127-life1'));
});

test('healthy operations are green; pending evaluations stay neutral; outcome progress uses real counts', () => {
  const out = context.mlModelHealth(pending, model, active);
  assert.match(out, /Model Health &amp; Lifecycle Monitoring/);
  assert.match(out, /class="mh-ops ok"[\s\S]*Healthy[\s\S]*All 8 operational validation checks passed\./);
  assert.match(out, /<small>Model Version<\/small><strong>RF V4<\/strong>/);
  assert.match(out, /<small>Features<\/small><strong>20\/20<\/strong>/);
  assert.match(out, /<small>Validation<\/small><strong>8\/8<\/strong>/);
  for (const [row, state] of [['Feature Drift', 'Baseline required'], ['Prediction Drift', 'Next monthly review'], ['Model Performance', 'Collecting outcomes'], ['Retraining', 'Pending evaluation']])
    assert.match(out, new RegExp(`<span>${row}</span><b class="mh-state pending">${state}</b>`));
  assert.match(out, /Outcome Tracking<\/span><b>33\.5%<\/b>/);
  assert.match(out, /width:33\.5%/);
  assert.match(out, /376 of 1,123 outcomes resolved · Evaluation target 80%/);
  assert.match(out, /<small>Returned<\/small><strong>238<\/strong>[\s\S]*<small>Non-return<\/small><strong>138<\/strong>[\s\S]*<small>Pending<\/small><strong>747<\/strong>/);
  assert.match(out, /<details class="mh-details"><summary>[\s\S]*Monitoring Policy &amp; Technical Details/);
  assert.doesNotMatch(out, /<details class="mh-details" open/);
  const details = out.slice(out.indexOf('<details class="mh-details"'));
  for (const text of ['Retraining decision criteria', 'Proposed policy, not validated', '09 Nov 2026 snapshot · 1,114 pets', 'Scored 10 Nov 2026 → outcomes through 27 Nov 2026', 'Operational validation checks', 'ml-pills'])
    assert.ok(details.includes(text), text);
});

test('a failed validation check turns operational health red with the check name', () => {
  const broken = { ...active, validation: checks.map((c, i) => i === 6 ? { ...c, status: 'FAILED' } : c) };
  const out = context.mlModelHealth(pending, model, broken);
  assert.match(out, /class="mh-ops bad"[\s\S]*Attention needed[\s\S]*Model file matches/);
  assert.match(out, /<small>Validation<\/small><strong>7\/8<\/strong>/);
});

test('evaluated performance shows the four metrics next to the historical test result', () => {
  const evaluated = { ...pending, status: 'HEALTHY', performance: { ...pending.performance, status: 'STABLE', resolved: 950, resolved_share: 0.85,
    metrics: { pr_auc: 0.76, precision: 0.6, recall: 0.88, f1: 0.71, threshold: 0.3632 } } };
  const out = context.mlModelHealth(evaluated, model, active);
  assert.match(out, /<span>Model Performance<\/span><b class="mh-state ok">Within tolerance/);
  assert.match(out, /<span>Retraining<\/span><b class="mh-state ok">Not needed/);
  for (const label of ['PR-AUC', 'Precision', 'Recall', 'F1']) assert.match(out, new RegExp(`<small>${label}</small><strong>[0-9.]+%</strong><em>Historical test`));
});

test('the duplicate "Feature and model health" section is replaced by the lifecycle section', () => {
  const src = read('observability.js');
  assert.match(src, /typeof mlModelHealth === 'function' \? mlModelHealth\(data\.model_health, model, active\) : mlHealth\(active, model\)/);
  const page = context.renderMlObservability({ ...pagePayload, model_health: pending });
  assert.doesNotMatch(page, /Feature and model health/);
  assert.equal((page.match(/Model Health &amp; Lifecycle Monitoring/g) || []).length, 1);
});
