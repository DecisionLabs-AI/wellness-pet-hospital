// Wellness AI Assistant (Quick Insights): launcher, predefined Q&A answers from dashboard data, popup behavior.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/static', name), 'utf8');
const html = read('portal.html'), css = read('wellness-assistant.css'), js = read('wellness-assistant.js');

function fakeElement(tag = 'div') {
  const listeners = {};
  return {
    tag, listeners, children: [], attributes: {}, hidden: false, className: '', textContent: '', type: '',
    setAttribute(k, v) { this.attributes[k] = v; }, append(...nodes) { this.children.push(...nodes); },
    replaceChildren() { this.children = []; }, focus() {}, scrollIntoView() {},
    offsetTop: 0, scrollHeight: 0, clientHeight: 0, scrolls: [], scrollTo(options) { this.scrolls.push(options); },
    addEventListener(type, fn) { listeners[type] = fn; }, click() { listeners.click?.(); },
  };
}
const textOf = (node) => [node.textContent, ...node.children.map(textOf)].filter(Boolean).join(' ');

function load(pathname, bridge) {
  const ids = ['wellness-assistant-open', 'wellness-assistant', 'wellness-assistant-questions', 'wellness-assistant-log', 'wellness-assistant-history',
    'wellness-assistant-minimize', 'wellness-assistant-close'];
  const els = Object.fromEntries(ids.map((id) => [id, fakeElement()]));
  const dialog = els['wellness-assistant'];
  dialog.open = false;
  dialog.show = () => { dialog.open = true; };
  dialog.showModal = () => { throw new Error('modal would block the launcher'); };
  dialog.close = () => { dialog.open = false; dialog.listeners.close?.(); };
  const docListeners = {};
  const context = vm.createContext({ location: { pathname }, window: { wellnessDashboard: bridge },
    document: { getElementById: (id) => els[id], createElement: (tag) => fakeElement(tag), addEventListener: (t, fn) => { docListeners[t] = fn; } } });
  vm.runInContext(js, context);
  const questions = els['wellness-assistant-questions'].children;
  const ask = (index) => {
    questions[index].click();
    const log = els['wellness-assistant-log'].children;
    return { user: textOf(log.at(-2)), bot: textOf(log.at(-1)) };
  };
  return { els, dialog, docListeners, questions, ask };
}

const management = { page: 'management', data: {
  selected_branch: { branch_name: 'Wellness Pet สาขาสุขุมวิท' }, totals: { revenue_cents: 1234567, visits: 4321, through: '2026-11-12' },
  trend: [{ bucket: '2025-05' }, { bucket: '2026-11' }], retention: { eligible: 1193, returned: 977 } } };

function crmBridge({ filters = {}, queue = '2026-11-12' } = {}) {
  const pets = [
    { priority_group: 'P1', is_high_risk: true, is_actionable: true, returned_on: '' },
    { priority_group: 'P1', is_high_risk: true, is_actionable: false, returned_on: '2026-11-11' },
    { priority_group: 'P2', is_high_risk: true, is_actionable: true, returned_on: '' },
    { priority_group: 'P3', is_high_risk: false, is_actionable: true, returned_on: '' },
    { priority_group: 'P4', is_high_risk: false, is_actionable: false, returned_on: '2026-11-12' },
  ];
  return { page: 'crm', snapshotAvailable: true,
    data: { branch: 'Wellness Pet สาขาสุขุมวิท', model_version: 'Random Forest V4', score_as_of_date: '2026-11-10', queue_as_of_date: queue },
    pets: (overrides) => {
      assert.equal(overrides['queue-view'], 'history', 'questions set their own queue scope');
      const priority = overrides.priority ?? filters.priority ?? '';
      return pets.filter((p) => !priority || p.priority_group === priority);
    },
    activeFilters: () => (filters.priority ? [`Priority: ${filters.priority}`] : []) };
}

test('launcher stays an icon-only white circle with sparkles; popup shows Quick Insights and no free-text controls', () => {
  const button = html.match(/<button id="wellness-assistant-open"[\s\S]*?<\/button>/)[0];
  assert.match(button, /aria-label="Wellness AI Assistant"/);
  assert.match(button, /<svg class="wellness-sparkles"/);
  assert.equal(button.replace(/<[^>]+>/g, '').trim(), '');
  const rule = css.match(/\.wellness-assistant-open \{[\s\S]*?\n\}/)[0];
  for (const part of ['width: 56px', 'height: 56px', 'border-radius: 50%', 'background: #fff', 'right: max(24px', 'bottom: max(24px']) assert.ok(rule.includes(part), part);
  const dialog = html.match(/<dialog id="wellness-assistant"[\s\S]*?<\/dialog>/)[0];
  assert.match(dialog, /Quick Insights/);
  assert.doesNotMatch(dialog, /Unavailable|<input|<textarea|Send message|attach/i);
  assert.match(dialog, /Predefined Q&amp;A/);
  assert.match(dialog, /not by a connected AI model/);
  assert.match(dialog, /Powered by verified dashboard data/);
  for (const asset of ['portal.js?v=20261126-dnd1', 'wellness-assistant.js?v=5b-fixed-layout', 'wellness-assistant.css?v=5b-fixed-layout'])
    assert.ok(html.includes(asset), asset);
  assert.doesNotMatch(js, /innerHTML|fetch\(|XMLHttpRequest/);
});

test('Management: exactly three questions, answered from the loaded warehouse totals with source, period and filters', () => {
  const { questions, ask } = load('/management', management);
  assert.deepEqual(questions.map((q) => q.textContent), ['What is the total net revenue?', 'How many visits were recorded?', 'What is the customer return rate?']);
  const revenue = ask(0);
  assert.equal(revenue.user, 'What is the total net revenue?');
  assert.match(revenue.bot, /THB 12,345\.67/);
  assert.match(revenue.bot, /Source Supabase PostgreSQL warehouse .*fct_invoice_lines/);
  assert.match(revenue.bot, /Period 2025-05 to 2026-11-12/);
  assert.match(revenue.bot, /Filters Branch: Wellness Pet สาขาสุขุมวิท/);
  assert.match(ask(1).bot, /4,321 visits were recorded/);
  assert.match(ask(2).bot, /81\.89%: 977 of 1,193 cohort-eligible pets/);
});

test('OPS/CRM: exactly three questions, counted from the verified snapshot with the active filters', () => {
  const plain = load('/crm', crmBridge());
  assert.deepEqual(plain.questions.map((q) => q.textContent),
    ['How many high-risk pets need follow-up?', 'How many P1 pets require immediate attention?', 'How many pets have returned since scoring?']);
  const high = plain.ask(0).bot;
  assert.match(high, /^2 high-risk pets are in the active follow-up queue/);
  assert.match(high, /Source Verified ML snapshot · Random Forest V4 · Wellness Pet สาขาสุขุมวิท/);
  assert.match(high, /Period Scored as of 2026-11-10; queue through 2026-11-12/);
  assert.match(high, /Filters None/);
  assert.match(plain.ask(1).bot, /^1 P1 pet .* is in the active follow-up queue/);
  assert.match(plain.ask(2).bot, /^2 scored pets have returned since scoring/);

  const filtered = load('/crm', crmBridge({ filters: { priority: 'P2' } }));
  const answer = filtered.ask(0).bot;
  assert.match(answer, /^1 high-risk pet is in the active follow-up queue.*Without the current filters: 2\./);
  assert.match(answer, /Filters Priority: P2/);
});

test('answers explain missing data instead of guessing', () => {
  assert.match(load('/crm', crmBridge({ queue: null })).ask(0).bot, /queue has not been refreshed/);
  assert.match(load('/crm', { page: 'crm', snapshotAvailable: false, data: {} }).ask(2).bot, /No verified CRM snapshot/);
  assert.match(load('/management', undefined).ask(0).bot, /still loading/);
  assert.match(load('/management', { error: 'Sukhumvit metrics are unavailable.' }).ask(1).bot, /could not be loaded: Sukhumvit metrics are unavailable\./);
});

test('launcher toggles the popup, Escape closes it, and close clears the conversation', () => {
  const { els, dialog, docListeners, ask } = load('/management', management);
  const launcher = els['wellness-assistant-open'];
  launcher.click();
  assert.equal(dialog.open, true);
  assert.equal(launcher.attributes['aria-expanded'], 'true');
  launcher.click();
  assert.equal(dialog.open, false);
  assert.equal(launcher.attributes['aria-expanded'], 'false');
  launcher.click();
  docListeners.keydown({ key: 'Escape' });
  assert.equal(dialog.open, false);
  launcher.click();
  ask(0);
  els['wellness-assistant-minimize'].click();
  assert.equal(els['wellness-assistant-log'].children.length, 2, 'minimize keeps the conversation');
  launcher.click();
  els['wellness-assistant-close'].click();
  assert.equal(els['wellness-assistant-log'].children.length, 0, 'close starts fresh');
});

test('popup has a fixed size; only the chat history scrolls; header, suggestions and footer stay fixed', () => {
  const popup = css.match(/\.wellness-assistant \{[\s\S]*?\n\}/)[0];
  assert.match(popup, /width: min\(360px, calc\(100vw - 32px\)\)/);
  assert.match(popup, /height: min\(580px, calc\(100dvh - 116px\)\)/);
  assert.match(popup, /overflow: hidden/);
  const history = css.match(/\.wellness-assistant-body \{[\s\S]*?\n\}/)[0];
  for (const part of ['flex: 1 1 auto', 'min-height: 0', 'overflow-y: auto', 'scrollbar-width: thin']) assert.ok(history.includes(part), part);
  assert.match(css, /\.wellness-assistant-heading \{\n  flex: 0 0 auto/);
  assert.match(css, /\.wellness-assistant-suggestions \{ flex: 0 0 auto/);
  assert.match(css, /\.wellness-assistant-footer \{ flex: 0 0 auto/);
  const dialog = html.match(/<dialog id="wellness-assistant"[\s\S]*?<\/dialog>/)[0];
  const historyBlock = dialog.slice(dialog.indexOf('id="wellness-assistant-history"'), dialog.indexOf('class="wellness-assistant-suggestions"'));
  assert.match(historyBlock, /id="wellness-assistant-log"/);
  assert.doesNotMatch(historyBlock, /id="wellness-assistant-questions"/, 'suggestions are outside the scrolling history');
});

test('asking a question scrolls the history pane to the newest question and answer', () => {
  const { els, ask } = load('/management', management);
  const history = els['wellness-assistant-history'];
  history.scrollHeight = 900; history.clientHeight = 300;
  ask(0);
  assert.equal(history.scrolls.length, 1);
  assert.equal(history.scrolls[0].top, 0, 'clamped to the question position (offsetTop 0 - 8 -> 0)');
  history.scrollHeight = 1200;
  ask(1);
  assert.equal(history.scrolls.length, 2);
});

test('portal sidebar: one shared markup for Management and OPS/CRM, outline icons, role indicator, sign out last', () => {
  const html = fs.readFileSync(path.join(__dirname, '../app/static/portal.html'), 'utf8');
  const js = fs.readFileSync(path.join(__dirname, '../app/static/portal.js'), 'utf8');
  const side = html.slice(html.indexOf('<aside class="side">'), html.indexOf('</aside>'));
  assert.match(html, /portal-sidebar\.css\?v=20261126-side1/);
  assert.match(side, /class="side-logo"><svg/);
  assert.match(side, /WELLNESS PET/);
  assert.doesNotMatch(side + js.slice(0, js.indexOf('async function api')), /asidebox|class="foot"|📊|🗂/u);
  assert.ok(side.indexOf('class="side-role"') < side.indexOf('side-signout'), 'role indicator above Sign out');
  assert.match(side, /side-signout"><svg[\s\S]*<span>Sign out<\/span>/);
  for (const text of ["'CRM Operations' : 'Business Analytics'", "'OPS/CRM Team' : 'Business Team'", "'CRM Operations' : 'Management'"]) assert.ok(js.includes(text), text);
  assert.equal((js.match(/CRM priorities combine predicted risk and observed historical value/g) || []).length, 2, 'guardrail shown in both dashboards');
});

test('one Data as of indicator: Management = verified DWH coverage, CRM = published queue date, DD MMM YYYY', () => {
  const js = fs.readFileSync(path.join(__dirname, '../app/static/portal.js'), 'utf8');
  assert.equal((js.match(/'Data as of: '/g) || []).length, 1, 'single formatter');
  assert.match(js, /by\('scope'\)\.textContent = dataAsOf\(d\.data_as_of\)/);
  assert.match(js, /by\('scope'\)\.textContent = dataAsOf\(snapshotAvailable \? d\.queue_as_of_date : null\)/);
  assert.doesNotMatch(js, /dataAsOf\(d\.(as_of|totals|score_as_of_date)/, 'never the scoring cutoff or a data max');
  assert.doesNotMatch(js.slice(js.indexOf('const MONTHS'), js.indexOf('async function api')), /new Date|Date\.now/);
  const fn = new Function(js.slice(js.indexOf('const MONTHS'), js.indexOf('by(\'scope\').textContent = dataAsOf(null)')) + 'return dataAsOf;')();
  assert.equal(fn('2026-11-25'), 'Data as of: 25 Nov 2026');
  assert.equal(fn('2026-01-05'), 'Data as of: 05 Jan 2026');
  assert.equal(fn(null), 'Data as of: —');
});
