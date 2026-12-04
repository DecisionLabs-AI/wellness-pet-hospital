// Pet Overview helpers: readable dates, age at prediction from real birth dates, recommendation split (no invention).
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const js = fs.readFileSync(path.join(__dirname, '../app/static/portal.js'), 'utf8');
const start = js.indexOf('const MONTH_NAMES'), end = js.indexOf('function crmPetOverview');
const { readableDate, ageAt, recommendation } = new Function(js.slice(start, end) + 'return { readableDate, ageAt, recommendation };')();

test('dates and age at prediction', () => {
  assert.equal(readableDate('2026-11-10'), '10 Nov 2026');
  assert.equal(readableDate(null), null);
  assert.equal(ageAt('2022-09-02', '2026-11-10'), '4 yr 2 mo');
  assert.equal(ageAt('2026-09-11', '2026-11-10'), '1 mo');
  assert.equal(ageAt(null, '2026-11-10'), null, 'missing birth date is not estimated');
  assert.equal(ageAt('2027-01-01', '2026-11-10'), null);
});

test('recommendation shows the snapshot wording, split for display only', () => {
  const rule = ['High risk · High value', 'Review first for potentially appropriate follow-up'];
  assert.deepEqual(recommendation({ recommended_review_action: 'Manual review first — check consent and appropriate follow-up.' }, rule),
    { title: 'Manual review first', text: 'Check consent and appropriate follow-up.' });
  assert.deepEqual(recommendation({ recommended_review_action: 'Monitor only; no automatic CRM action.' }, rule), { title: 'Monitor only', text: 'No automatic CRM action.' });
  assert.equal(recommendation({}, rule).title, 'Staff review for personalized follow-up');
});

test('panel markup: status under KPIs bound to the review form, rule-based note, verified-promotion wording', () => {
  assert.match(js, /\$\{statusControl\}\s*<section class="crm-offer">/);
  assert.match(js, /<select name="status" form="\$\{formId\}">[\s\S]*<button class="btn" type="submit" form="\$\{formId\}">Update status<\/button>/);
  assert.match(js, /not generated live by AI\. Staff review is required before any contact\./);
  assert.match(js, /No verified promotion available\./);
  assert.match(fs.readFileSync(path.join(__dirname, '../app/static/portal.html'), 'utf8'), /pet-overview\.css\?v=20261126-dnd1[\s\S]*portal\.js\?v=20261126-dnd1/);
});

test('kanban drag & drop: draggable cards, one drop zone per status, saves via the review API with the existing note', () => {
  assert.match(js, /class="petcard[^"]*"[^>]*draggable="true" data-pet="\$\{id\}"/);
  assert.match(js, /statuses\.map\(st=>`<div class="drop-zone" data-drop-status="\$\{esc\(st\)\}">Move to \$\{esc\(st\)\}<\/div>`\)/);
  assert.match(js, /const fields=\{status:next,note:previous\?\.note\?\?''\};/);
  assert.match(js, /api\('\/api\/crm\/reviews\/'\+encodeURIComponent\(id\),\{method:'PUT'/);
  assert.match(js, /if\(saving\|\|\(previous\?\.status\|\|'Pending'\)===next\)return;/, 'same-column drop is a no-op');
  assert.match(fs.readFileSync(path.join(__dirname, '../app/static/pet-overview.css'), 'utf8'), /\.board\.dragging \.drop-zones \{ display: grid; \}/);
});
