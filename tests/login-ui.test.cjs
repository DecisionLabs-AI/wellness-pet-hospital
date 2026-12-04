const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('demo cards switch the username and focus password without submitting', () => {
  const username = {value:'', addEventListener(type, cb) { this[type] = cb; }};
  const password = {value:'', focus() { this.focused = true; }};
  const cards = ['platform','business','crm'].map(demoUser => ({
    dataset:{demoUser}, setAttribute(_, value) { this.pressed = value; },
    addEventListener(type, cb) { this[type] = cb; },
  }));
  const source = fs.readFileSync(path.join(__dirname,'../app/static/login.js'),'utf8');
  vm.runInNewContext(source, {document:{
    querySelector: selector => selector.includes('username') ? username : password,
    querySelectorAll: () => cards,
  }});
  for (const chosen of cards) {
    password.value = 'typed for a previous user';
    chosen.click();
    assert.equal(username.value, chosen.dataset.demoUser);
    assert.equal(password.value, '');
    assert.equal(password.focused, true);
    assert.deepEqual(cards.filter(card => card.pressed === 'true'), [chosen]);
  }
  username.value = 'custom-user';
  username.input();
  assert.ok(cards.every(card => card.pressed === 'false'));
});

test('login template: paw brand, three role cards with icons and radios, SQL Explorer gone, password toggle', () => {
  const py = fs.readFileSync(path.join(__dirname, '../app/portal.py'), 'utf8');
  assert.match(py, /login\.css\?v=20261126-login1/);
  assert.match(py, /class="login-paw"[\s\S]*WELLNESS PET HOSPITAL/);
  assert.match(py, /_role_card\("platform", "Data Platform", "DAGs · Monitoring · ML Observability"\)/);
  assert.match(py, /_role_card\("business", "Business", "Management Dashboard"\)/);
  assert.match(py, /_role_card\("crm", "OPS\/CRM", "CRM Operations Dashboard"\)/);
  assert.doesNotMatch(py, /SQL Explorer/);
  assert.match(py, /class="role-icon">[\s\S]*class="role-radio"/);
  assert.match(py, /<button type="button" class="login-reveal" aria-label="Show password" aria-pressed="false"/);
  assert.match(py, /<button type="submit" class="login-submit">Sign in/);
  assert.match(py, /login-form\.js\?v=20261126-login1/);
});

test('password toggle switches the input type and labels without touching the value', () => {
  const attrs = {}; const secret = { type: 'password', value: 'x', focus() {} };
  const reveal = { setAttribute(k, v) { attrs[k] = v; }, addEventListener(_, cb) { this.click = cb; } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../app/static/login-form.js'), 'utf8'),
    { document: { querySelector: (s) => s.includes('reveal') ? reveal : secret } });
  reveal.click();
  assert.equal(secret.type, 'text'); assert.equal(attrs['aria-pressed'], 'true'); assert.equal(attrs['aria-label'], 'Hide password');
  reveal.click();
  assert.equal(secret.type, 'password'); assert.equal(attrs['aria-label'], 'Show password'); assert.equal(secret.value, 'x');
});
