// Full-pipeline recovery panel: failed run readiness, resumed-run lineage, preserved original, versioned assets.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const timers = [];
const context = vm.createContext({ esc: (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), fmtDate: (v) => v || '—',
  state: { activeDag: { dag_id: 'wph_full_pipeline' }, viewVersion: 1 }, window: { setTimeout: (fn) => timers.push(fn) }, AbortSignal, encodeURIComponent });
vm.runInContext(read("resume.js"), context);
const resumeState = vm.runInContext("resumeState", context);

const plan = (ready) => ({ resumable: ready, failed_step: 'wph_raw_to_stg', reasons: ready ? [] : ['STG batch is not verified and complete (visits: FAILED).'],
  recovery_runs: ready ? [{ run_id: 'raw_retry', dag_id: 'wph_raw_to_stg', status: 'SUCCESS', finished_at: 'x' }] : [],
  stg_batch: { complete: ready, verified_files: ready ? 18 : 17, required_files: 18, problems: [] },
  stages: [{ step: 'wph_raw_to_stg', action: 'REUSE', reason: 'Recovered by child retry' }, { step: 'wph_stg_to_postgres', action: 'RUN', reason: 'Not completed' },
           { step: 'wph_crm_daily_ops', action: 'RUN', reason: 'Not completed' }] });

test('failed run: loads readiness once per view, Resume enabled only when ready', () => {
  const run = { run_id: 'f1', status: 'FAILED', tasks: [], resumed_by: [] };
  let html = context.resumePanelHtml(run);
  assert.equal(timers.length, 1, 'readiness requested for this view');
  Object.assign(resumeState, { runId: 'f1', view: 1, loading: false, data: plan(false) });
  html = context.resumePanelHtml(run);
  assert.equal(timers.length, 1, 'no repeated request on re-render');
  assert.match(html, /<button class="primary" disabled[^>]*>▶ Resume pipeline/);
  assert.match(html, /17\/18 files verified/);
  assert.match(html, /Not ready:<\/b> STG batch is not verified/);
  resumeState.data = plan(true);
  html = context.resumePanelHtml(run);
  assert.match(html, /<button class="primary"\s+title="Resume from the failed stage/);
  assert.match(html, /raw_retry<\/button> <span class="resume-outcome SUCCESS">SUCCESS/);
  assert.match(html, /RAW → STG<\/span>\s*<span class="resume-action reuse">Reuse[\s\S]*STG → PostgreSQL<\/span>\s*<span class="resume-action run">Run/);
  context.state.viewVersion = 2;  // opening the run again re-checks
  context.resumePanelHtml(run);
  assert.equal(timers.length, 2);
});

test('resumed run shows lineage and outcomes; failed original links to its resume', () => {
  const resumed = { run_id: 'r1', status: 'SUCCESS', resumed_by: [], metadata: { resume_of: 'f1', recovery_runs: ['raw_retry'], resume_plan: plan(true).stages },
    tasks: [{ task_id: 'wph_raw_to_stg', status: 'SKIPPED' }, { task_id: 'wph_stg_to_postgres', status: 'SUCCESS' }, { task_id: 'wph_crm_daily_ops', status: 'SUCCESS' }] };
  const html = context.resumePanelHtml(resumed);
  assert.match(html, /Resumed run[\s\S]*Resumes failed run <button class="link"[^>]*>f1<\/button>[\s\S]*after child retry/);
  assert.match(html, /resume-outcome SKIPPED">REUSED/);
  assert.equal((html.match(/resume-outcome SUCCESS">SUCCESS/g) || []).length, 2);
  const original = { run_id: 'f1', status: 'FAILED', tasks: [], resumed_by: [{ run_id: 'r1', status: 'SUCCESS' }] };
  assert.match(context.resumePanelHtml(original), /This failed run is preserved\. It was resumed by[\s\S]*r1<\/button>/);
  assert.doesNotMatch(context.resumePanelHtml(original), /Resume pipeline/);
});

test('assets are versioned and hooked into the run explorer', () => {
  const html = read('index.html');
  assert.match(html, /resume\.css\?v=20261126-resume4/);
  assert.match(html, /resume\.js\?v=20261126-resume4/);
  assert.match(read('app.js'), /resumePanelHtml\(run\)/);
  assert.doesNotMatch(read('resume.js'), /setInterval/);
});

test('while checking: spinner, elapsed seconds, plain explanation and a disabled "Checking…" button', () => {
  const ctx = vm.createContext({ esc: (v) => String(v ?? ''), fmtDate: (v) => v, state: { activeDag: { dag_id: 'wph_full_pipeline' }, viewVersion: 9 },
    window: { setTimeout: () => {} }, AbortSignal, encodeURIComponent, Date: { now: () => 1_012_000 } });
  vm.runInContext(read('resume.js'), ctx);
  const rs = vm.runInContext('resumeState', ctx);
  Object.assign(rs, { runId: "f9", view: 9, loading: true, startedAt: 1_000_000, data: null });
  const html = ctx.resumePanelHtml({ run_id: 'f9', status: 'FAILED', tasks: [], resumed_by: [] });
  assert.match(html, /class="resume-panel checking"/);
  assert.match(html, /class="resume-spinner"/);
  assert.match(html, /Checking recovery readiness… <span id="resumeElapsed">12 s<\/span>/);
  assert.match(html, /reading the 18 STG and 18 RAW files from storage/);
  assert.match(html, /<button class="primary" disabled[^>]*>Checking…<\/button>/);
  Object.assign(rs, { loading: false, data: { resumable: false, failed_step: 'wph_raw_to_stg', reasons: ['x'], recovery_runs: [], stages: [],
    stg_batch: { complete: false, verified_files: 17, required_files: 18, storage_checked: false, check_ms: 2 } } });
  assert.match(ctx.resumePanelHtml({ run_id: 'f9', status: 'FAILED', tasks: [], resumed_by: [] }), /Answered from the run history; no storage read needed/);
});
