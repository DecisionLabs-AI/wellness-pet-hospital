// Pipeline Settings UI: global processing mode page, mode chip beside Run DAG, mode recorded per run.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const context = vm.createContext({ esc: (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), fmtDate: (v) => v,
  $: () => null, api: async () => ({ processing_mode: 'INCREMENTAL' }), state: {}, toast: () => {} });
vm.runInContext(read('settings.js'), context);
const settingsState = vm.runInContext('settingsState', context);

test('mode chip only for RAW → STG and the full pipeline; recorded mode shown per run', () => {
  // Effective mode per DAG comes from the server (Force only where checked).
  settingsState.data = { processing_mode: 'FORCE_REPROCESS', apply_to_dags: ['wph_raw_to_stg'],
    effective: { wph_raw_to_stg: 'FORCE_REPROCESS', wph_full_pipeline: 'INCREMENTAL' } };
  assert.match(context.modeChipHtml('wph_raw_to_stg'), /class="mode-chip force"[^>]*>Mode: <b>Force Reprocess<\/b>/);
  assert.match(context.modeChipHtml('wph_full_pipeline'), /class="mode-chip "[^>]*>Mode: <b>Incremental<\/b>/);
  settingsState.data.effective.wph_stg_to_postgres = 'FORCE_REPROCESS';
  assert.match(context.modeChipHtml('wph_stg_to_postgres'), /Force Reprocess/);
  assert.match(context.modeChipHtml('wph_crm_daily_ops') || 'none', /none|Incremental/);
  assert.equal(context.modeChipHtml('wph_pet_model_score'), '', 'scoring is excluded');
  assert.match(context.runModeHtml({ metadata: { processing_mode: 'INCREMENTAL' } }), /Incremental Processing<\/span> · captured when the run was queued/);
  assert.equal(context.runModeHtml({ metadata: {} }), '');
  assert.match(context.runModeCell({ metadata: {} }), /—/);
});

test('Apply to DAGs: checkboxes, select/deselect all, unsaved scope enables Save', () => {
  let html = '';
  vm.runInContext("$ = () => ({ set innerHTML(v) { globalThis.__html = v; } })", context);
  const all = ['wph_full_pipeline', 'wph_raw_to_stg', 'wph_stg_to_postgres', 'wph_crm_daily_ops'];
  settingsState.data = { processing_mode: 'FORCE_REPROCESS', apply_to_dags: all,
    effective: Object.fromEntries(all.map((d) => [d, 'FORCE_REPROCESS'])), updated_at: null };
  settingsState.draft = 'FORCE_REPROCESS'; settingsState.scope = [...all];
  context.renderSettings(); html = vm.runInContext('globalThis.__html', context);
  assert.match(html, /<h3>Apply to DAGs<\/h3><button type="button" class="link-button" onclick="setAllScope\(false\)">Deselect all/);
  assert.equal((html.match(/<input type="checkbox" checked/g) || []).length, 4);
  assert.match(html, /4 of 4 DAGs selected\. Unselected DAGs use Incremental Processing\./);
  assert.doesNotMatch(html, /wph_pet_model_score<\/b>/);
  assert.match(html, /Passes its mode to all child DAGs[\s\S]*wph_stg_to_postgres[\s\S]*re-upsert every row[\s\S]*wph_crm_daily_ops[\s\S]*republish the queue/);
  assert.match(html, /<button class="primary" disabled/);
  context.toggleScope('wph_full_pipeline', false); html = vm.runInContext('globalThis.__html', context);
  assert.match(html, /3 of 4 DAGs selected/);
  assert.match(html, /Unsaved changes[\s\S]*<button class="primary" {2}onclick="saveSettings\(\)">Save Settings/);
  assert.match(html, /onclick="setAllScope\(true\)">Select all/);
  context.setAllScope(false);
  assert.deepEqual([...settingsState.scope], []);
});

test('page markup: sidebar Settings entry, page section, versioned assets, Run History mode column', () => {
  const html = read('index.html');
  assert.match(html, /data-page="settings"><svg[\s\S]*?<span>Settings<\/span>/);
  assert.match(html, /<section id="page-settings" class="page">[\s\S]*Pipeline Settings[\s\S]*id="settingsContent"/);
  assert.match(html, /settings\.css\?v=20261126-scope1/);
  assert.match(html, /settings\.js\?v=20261126-4dags2/);
  assert.match(html, /<th>DAG<\/th>\s*<th>Mode<\/th>/);
  const app = read('app.js');
  assert.match(app, /modeChipHtml\(dag\.dag_id\)[\s\S]{0,20}<button class="primary" onclick="runCurrentDag\(\)">▶ Run DAG/);
  assert.match(app, /page === 'settings' && typeof loadSettings === 'function'\) loadSettings\(\)/);
  assert.doesNotMatch(read('settings.js'), /setInterval|localStorage/);
});
