// Task × Run history header: horizontal date / time (Asia/Bangkok), tooltip with full timestamp, load date, run ID.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const app = read('app.js');
const start = app.indexOf('function runHeadingParts'), end = app.indexOf('function renderRunExplorer');
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const fmtDate = (v) => new Date(v).toLocaleString('en-GB', { timeZone: 'Asia/Bangkok', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
const make = (state) => new Function('esc', 'fmtDate', 'state', app.slice(start, end) + 'return { runHeadingParts, runHeadingHtml };')(esc, fmtDate, state);

test('two horizontal lines in Asia/Bangkok time', () => {
  const { runHeadingParts } = make({});
  assert.deepEqual(runHeadingParts('2026-11-26T15:23:05Z'), { day: '26 Nov', time: '22:23' });
  assert.deepEqual(runHeadingParts('2026-11-26T17:10:00Z'), { day: '27 Nov', time: '00:10' }, 'date rolls over in Bangkok');
});

test('header cell: tooltip has full timestamp, load date and run ID; selected run is marked', () => {
  const { runHeadingHtml } = make({ activeRun: { run_id: 'r1' } });
  const html = runHeadingHtml({ run_id: 'r1', load_date: '2026-11-25', started_at: '2026-11-26T15:23:05Z' });
  assert.match(html, /<th class="run-heading active" scope="col"><button title="Executed 26 Nov 2026, 22:23:05 \(Asia\/Bangkok\)\nLoad date 2026-11-25\nRun ID r1"/);
  assert.match(html, /<span>26 Nov<\/span><small>22:23<\/small><\/button>/);
  assert.match(html, /onclick="selectRun\('r1'\)"/);
});

test('grid markup and CSS: no rotation, 72px run columns, sticky task column and header, assets versioned', () => {
  assert.match(app, /<table class="history-matrix" style="width:\$\{220 \+ runColumns\.length \* 72\}px"><colgroup><col class="task-column">/);
  const css = read('run-grid.css');
  assert.match(css, /\.history-matrix \.run-heading button \{[^}]*transform: none;/);
  assert.match(css, /col\.run-column \{ width: 72px; \}/);
  assert.match(css, /tbody td:first-child \{ position: sticky; left: 0;/);
  assert.match(css, /thead th \{ position: sticky; top: 0;/);
  const html = read('index.html');
  assert.ok(html.indexOf('styles.css?v=') < html.indexOf('run-grid.css?v=20261126-crmpub1'), 'loaded after styles.css');
  assert.match(html, /app\.js\?v=20261126-taskmode1/);
});

test('CRM run detail shows execution and publication separately; Run History marks unpublished runs', () => {
  const s = app.indexOf('const CRM_PUBLICATION_CLASS'), e = app.indexOf('function renderRunExplorer');
  const { crmPublicationHtml, crmPublicationNote } = new Function('esc', app.slice(s, e) + 'return { crmPublicationHtml, crmPublicationNote };')(esc);
  const run = { status: 'SUCCESS', metadata: { crm_publication: { publication_status: 'NOT_PUBLISHED_NEWER_ACTIVE',
    publication: 'Not published — newer active queue preserved', active_queue_as_of_date: '2026-11-26', active_snapshot: true } } };
  const html = crmPublicationHtml(run);
  assert.match(html, /class="crm-publication not-published"><span><small>Execution<\/small><b>SUCCESS<\/b>/);
  assert.match(html, /<small>Publication<\/small><b>Not published — newer active queue preserved<\/b>/);
  assert.match(html, /<small>Active CRM queue<\/small><b>2026-11-26<\/b>/);
  assert.match(crmPublicationNote(run), /Not published · newer active queue preserved/);
  assert.equal(crmPublicationNote({ metadata: { crm_publication: { publication_status: 'PUBLISHED' } } }), '');
  assert.equal(crmPublicationHtml({ status: 'RUNNING', metadata: run.metadata }), '');
});

test('Task Details: Load date and recorded Processing mode above Source path (both views)', () => {
  const s = app.indexOf('const MODE_DAG_IDS'), e = app.indexOf('function renderRunExplorer');
  const runProcessingMode = new Function(app.slice(s, e) + 'return runProcessingMode;')();
  assert.equal(runProcessingMode({ dag_id: 'wph_raw_to_stg', metadata: { processing_mode: 'FORCE_REPROCESS' } }), 'Force Reprocess');
  assert.equal(runProcessingMode({ dag_id: 'wph_crm_daily_ops', metadata: { processing_mode: 'INCREMENTAL' } }), 'Incremental Processing');
  assert.equal(runProcessingMode({ dag_id: 'wph_stg_to_postgres', metadata: {} }), 'Not recorded (run predates Processing Mode)');
  assert.equal(runProcessingMode({ dag_id: 'wph_pet_model_score', metadata: {} }), 'Not applicable');
  assert.match(app, /<dt>Executed<\/dt><dd>\$\{fmtDate\(task\.started_at\)\}<\/dd><dt>Load date<\/dt><dd>\$\{esc\(run\?\.load_date \|\| '—'\)\}<\/dd><dt>Processing mode<\/dt><dd>\$\{esc\(runProcessingMode\(run\)\)\}<\/dd><dt>Source path<\/dt>/);
  assert.match(app, /\['Load date', run\.load_date\][\s\S]{0,200}\['Processing mode', runProcessingMode\(run\)\], \['Source path', task\.source_path\]/);
  assert.doesNotMatch(app.slice(s, e), /detailDate|settingsState/, 'never the date picker or current settings');
});
