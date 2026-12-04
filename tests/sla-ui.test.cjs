// SLA Monitoring UI: cards, summary table, observation wording (never shown as arrival), delays and source table.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const context = vm.createContext({ esc: (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), $: () => null, api: async () => ({}), Intl, Date, Math, JSON, String });
vm.runInContext(read('sla.js'), context);

const card = (key, name, status, extra = {}) => ({ key, name, description: name, status, target: '2026-11-13T08:00:00+07:00', completed_at: null,
  observed_by: null, observed_after: null, exact: false, basis: null, delay_seconds: null, delay_is_minimum: false, detail: 'detail', cause: null, ...extra });
const data = {
  load_date: '2026-11-12', delivery_date: '2026-11-13', timezone: 'Asia/Bangkok', checked_at: '2026-11-13T09:10:00+07:00', config: { delivery_offset_days: 1 },
  slas: [
    card('source_delivery', 'Source Delivery', 'LATE', { observed_after: '2026-11-13T08:30:00+07:00', observed_by: '2026-11-13T09:10:00+07:00', delay_seconds: 1800, delay_is_minimum: true }),
    card('data_availability', 'Data Availability', 'BREACHED', { target: '2026-11-13T08:15:00+07:00', delay_seconds: 3300, delay_is_minimum: true, cause: 'Source delay' }),
    card('crm_availability', 'CRM Availability', 'ON TIME', { target: '2026-11-13T08:30:00+07:00', completed_at: '2026-11-13T08:25:00+07:00', exact: true, basis: 'Verified CRM Daily Ops run' }),
  ],
  sources: { required: 18, present: 18, storage_error: null, files: [
    { file: 'visits.csv', status: 'LATE', arrival_at: null, arrival_basis: null, first_seen_at: '2026-11-13T09:10:00+07:00', last_missing_at: '2026-11-13T08:30:00+07:00', modified_at: null, size: 2048, validation: 'SUCCESS' },
    { file: '<b>x</b>.csv', status: 'ON TIME', arrival_at: '2026-11-13T07:30:00+07:00', arrival_basis: 'Google Drive createdTime', first_seen_at: null, last_missing_at: null, modified_at: null, size: null, validation: 'NOT RUN' }] },
};

test('three cards with status, target, actual and delay; observations are never shown as arrival', () => {
  const html = context.renderSla(data);
  // Display labels MET / LATE / PENDING / UNKNOWN; the recorded backend status stays in the title.
  assert.match(html, /sla-pill late" title="Recorded status: LATE">LATE</);
  assert.match(html, /sla-pill breached" title="Recorded status: BREACHED">LATE</);
  assert.match(html, /sla-pill on-time" title="Recorded status: ON TIME">MET</);
  assert.doesNotMatch(html, />ON TIME<|>BREACHED</);
  assert.match(html, /Not complete · still open/);
  assert.match(html, /after 13 Nov, 08:30[\s\S]*Arrival time not recorded · seen missing after the deadline/);
  assert.match(html, /≥ 30m/);
  assert.match(html, /≥ 55m/);
  assert.match(html, /13 Nov, 08:25<\/span><span class="sla-evidence recorded">Recorded<\/span><small>Verified CRM Daily Ops run/);
  assert.match(html, /On time/);
  assert.match(html, /<b>Source delay<\/b>/);
  assert.equal((html.match(/class="sla-card /g) || []).length, 3);
});

test('summary table replaces the timeline; observed times are labelled Observed', () => {
  const html = context.renderSla(data);
  assert.doesNotMatch(html, /sla-timeline|sla-track/);
  assert.match(html, /<th>SLA<\/th><th>Target Time<\/th><th>Actual Time<\/th><th>Delay<\/th><th>Status<\/th>/);
  assert.equal((html.match(/class="sla-tr /g) || []).length, 3);
  assert.match(html, /after 13 Nov, 08:30<\/span><span class="sla-evidence observed">Observed<\/span>/);
  assert.doesNotMatch(html, /—<\/span><span class="sla-evidence/, 'no evidence badge without a time');
});

test('load-date selector and collapsible 18-file source table', () => {
  const html = context.renderSla(data);
  assert.match(html, /<input id="slaLoadDate" type="date" value="2026-11-12" onchange="loadSla\(this.value\)">/);
  assert.match(html, /Run SLA check/);
  assert.match(html, /<details class="sla-sources"><summary>Source delivery · 18\/18 required files/);
  assert.match(html, /visits\.csv[\s\S]*Not recorded/);
  assert.doesNotMatch(html, /<b>x<\/b>/, 'file names are escaped');
  assert.match(html, /First read by pipeline \/ first seen \/ last seen missing are observations \(not arrival\)/);
});

test('durations and statuses format compactly', () => {
  assert.equal(context.slaDuration(59 * 60), '59m');
  assert.equal(context.slaDuration(3 * 3600 + 5 * 60), '3h 05m');
  assert.equal(context.slaDuration(13 * 86400 + 14 * 3600), '13d 14h');
  assert.equal(context.slaDelay({ status: 'PENDING', delay_seconds: null }), '—');
  assert.equal(context.slaDelay({ status: 'UNKNOWN', delay_seconds: null }), '—');
});

test('Monitoring page hosts the SLA panel with versioned assets and loads it only on manual actions', () => {
  const html = read('index.html');
  const monitoring = html.slice(html.indexOf('id="page-monitoring"'), html.indexOf('id="page-observability"'));
  assert.match(monitoring, /<section id="slaPanel" class="panel sla-panel"/);
  assert.match(html, /sla\.css\?v=20261126-sla6/);
  assert.match(html, /sla\.js\?v=20261126-sla5/);
  assert.match(read('app.js'), /page === 'monitoring' && typeof loadSla === 'function'\) loadSla\(\)/);
  assert.doesNotMatch(read('sla.js'), /setInterval|setTimeout/);
});
