// ML Observability dashboard: Sukhumvit-only main view, historical/current separation, Monitoring data quality.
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

const bins = Array.from({ length: 10 }, (_, i) => ({ low: i / 10, high: (i + 1) / 10 }));
const cohort = (pets, counts, histogram, high) => ({ pets, priority_counts: counts, histogram, at_or_above_policy_threshold: high, risk: { min: 0.2, median: 0.5, mean: 0.5, max: 0.9 } });
const payload = {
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
const split = out => { const i = out.indexOf('class="panel ml-tech"'); return [out.slice(0, i), out.slice(i)]; };

test('ML page is named ML Observability, and data quality lives under Monitoring', () => {
  assert.match(html, /<span>ML Observability<\/span>/);
  assert.doesNotMatch(html, /Data Observability/);
  const monitoring = html.slice(html.indexOf('id="page-monitoring"'), html.indexOf('id="page-observability"'));
  assert.match(monitoring, /id="monitorDataQuality"[\s\S]*Pipeline data quality[\s\S]*id="dataQualityContent"/);
  const ml = html.slice(html.indexOf('id="page-observability"'), html.indexOf('id="page-sql"'));
  assert.doesNotMatch(ml, /dataQuality|Pipeline data quality/);
  assert.doesNotMatch(read('observability.js'), /api\('\/api\/observability'\)|RAW volume|renderPipelineQuality/);
  assert.match(read('data-quality.js'), /\/api\/observability/);
});

test('main dashboard shows Sukhumvit KPIs and charts only; full-population numbers stay in technical evidence', () => {
  const [main, technical] = split(context.renderMlObservability(payload));
  for (const text of ['Sukhumvit scored pets', 'High-risk pets', 'Feature completeness', 'Validation', '396', '56', '14.1%', '100.0%', '2/2',
                      'Priority distribution', 'Risk score distribution', 'High-risk proportion', 'Monthly scoring history', 'Feature and model health'])
    assert.ok(main.includes(text), text);
  assert.doesNotMatch(main, /1,123|6,931|5,808|wph__2026-11-10__abc|a{64}/);
  assert.match(main, /<svg[^>]*role="img"/);
  for (const text of ['1,123', '6,931', 'wph__2026-11-10__abc', 'a'.repeat(64), 'Full-population reconciliation']) assert.ok(technical.includes(text), text);
});

test('historical evaluation is visually separate from current scoring', () => {
  const [main] = split(context.renderMlObservability(payload));
  assert.match(main, /Historical holdout · not current scoring/);
  for (const text of ['PR-AUC', 'Precision', 'Recall', 'F1', '77.5%', '60.5%', '89.4%', '72.2%', 'Validation 79.1%']) assert.ok(main.includes(text), text);
  assert.ok(main.indexOf('Model evaluation') < main.indexOf('Priority distribution'));
});

test('chart marks come from the API values and the cut-off is drawn', () => {
  const out = context.renderMlObservability(payload);
  assert.equal((out.match(/class="ml-col"/g) || []).length, 10);
  assert.match(out, /High-risk ≥ 0\.696/);
  assert.match(out, /Risk 0\.5–0\.6\n123 Sukhumvit pets/);
  assert.match(out, /width:5\.1%|width:\d+\.\d%;background:var\(--ml-p1\)/);
});

test('untrusted text is escaped and an unverified snapshot never shows current results', () => {
  const evil = JSON.parse(JSON.stringify(payload));
  evil.active.snapshot_id = '<img src=x onerror=1>';
  evil.history[0].snapshot_id = '<b>x</b>';
  assert.doesNotMatch(context.renderMlObservability(evil), /<img src=x|<b>x/);
  const out = context.renderMlObservability({ ...payload, active: { status: 'UNVERIFIED', snapshot_id: 's', reason: 'checksum mismatch' } });
  assert.match(out, /No verified scoring snapshot/);
  assert.doesNotMatch(out, /Priority distribution|Sukhumvit scored pets/);
  assert.match(context.mlHeaderChips({ ...payload, active: { status: 'UNVERIFIED' } }), /UNVERIFIED/);
});

test('dashboard stylesheet is loaded and versioned together with its script (no stale-CSS mismatch)', () => {
  const css = html.match(/href="\/static\/ml-observability\.css\?v=([^"]+)"/);
  const js = html.match(/src="\/static\/observability\.js\?v=([^"]+)"/);
  assert.ok(css && js, 'both assets are linked');
  assert.equal(css[1], js[1]);
  const sheet = read('ml-observability.css');
  for (const selector of ['.ml-kpis', '.ml-kpi', '.ml-eval', '.ml-metric', '.ml-meter', '.ml-charts', '.ml-bar-track', '.ml-col-bar', '.ml-pills', '.ml-pill', '.ml-tech'])
    assert.ok(sheet.includes(selector + ' ') || sheet.includes(selector + ','), selector);
  assert.doesNotMatch(read('styles.css'), /\.ml-/);
});

test('histogram SVG carries its own size and paint so it can never render oversized or black', () => {
  const out = vm.runInContext('renderMlObservability', context)({ ...payload });
  assert.match(out, /<svg viewBox="0 0 440 214" width="100%" style="max-width:100%;height:auto;display:block"/);
  assert.match(out, /class="ml-col-bar" fill="#0f9187"/);
  assert.match(out, /class="ml-zone" fill="#173651" fill-opacity="0\.07"/);
});
