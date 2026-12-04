// UI state regression checks with a fake DOM, API and clock. No real jobs run.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { test } = require('node:test');

const sourcePath = path.join(__dirname, '../app/static/app.js');
const source = fs.readFileSync(sourcePath, 'utf8');

test('SQLite launch tile is hidden without deleting its history definition', () => {
  const h = harness();
  h.evaluate(`state.dags = ['wph_stg_to_sqlite','wph_stg_to_postgres'].map(dag_id => ({dag_id,enabled:true,description:'DWH',tags:[],recent:[],last_run:null})); renderDags()`);
  assert.doesNotMatch(h.element('dagRows').innerHTML, /wph_stg_to_sqlite/);
  assert.match(h.element('dagRows').innerHTML, /wph_stg_to_postgres/);
  assert.equal(h.element('countAll').textContent, 1);
  assert.equal(h.evaluate('state.dags.length'), 2);
});

test('cumulative DWH counts distinguish historical observations from verified current rows', () => {
  const h = harness();
  const html = h.evaluate(`runSummaryHtml({dag_id:'wph_stg_to_sqlite',status:'SUCCESS',source_rows:100,loaded_rows:10,rejected_rows:0,duration_ms:1000,tasks:[{events:[{phase:'BUILD_CURRENT'}]}]})`);
  assert.match(html, /Historical input observations/);
  assert.match(html, /Verified current rows/);
  assert.match(html, /deduplicated by business key/);
  assert.match(html, /RECONCILE_CURRENT/);
});

test('successful DWH logs show verified totals, not a task failed warning', () => {
  const h = harness();
  h.evaluate("state.inspectorTab='logs';state.detailHistory=[]");
  const html = h.evaluate(`taskInspector({task_id:'fct_payments',status:'SUCCESS',message:'Verified persisted rows',events:[{phase:'RECONCILE_DWH',status:'SUCCESS',metadata:{expected_totals:{paid_amount:'59725.26'},actual_totals:{paid_amount:'59725.26'}}}]},{run_id:'test'})`);
  assert.match(html, /Task completed/);
  assert.match(html, /59725.26/);
  assert.doesNotMatch(html, /Task failed|How to fix|\[object Object\]/);
  assert.match(html, /normal-log/);
});

test('Frequency column shows intended frequency only and keeps manual tags', () => {
  const h = harness();
  const ids = ['wph_full_pipeline', 'wph_raw_to_stg', 'wph_pet_model_score', 'wph_crm_daily_ops', 'wph_stg_to_postgres'];
  h.evaluate(`state.dags = ${JSON.stringify(ids)}.map(dag_id => ({dag_id,enabled:true,description:'',tags:['dp-core','manual'],recent:[],last_run:null})); renderDags()`);
  const rows = h.element('dagRows').innerHTML;
  assert.equal(h.evaluate("dagFrequency('wph_pet_model_score')"), 'Monthly');
  for (const id of ids.filter(id => id !== 'wph_pet_model_score')) assert.equal(h.evaluate(`dagFrequency('${id}')`), 'Daily');
  assert.doesNotMatch(rows, /Manual ·|· T-1|>Manual</);
  assert.equal((rows.match(/<span class="tag">manual<\/span>/g) || []).length, ids.length);
  const index = fs.readFileSync(path.join(__dirname, '../app/static/index.html'), 'utf8');
  assert.match(index, /<th title="Intended run frequency\. Manual execution in MVP\.">Frequency<\/th>/);
  assert.doesNotMatch(index, /<th>Schedule<\/th>/);
});

test('sidebar: Data Operations pages with outline icons; role profile then Sign out at the bottom; environment in header', () => {
  const index = fs.readFileSync(path.join(__dirname, '../app/static/index.html'), 'utf8');
  const sidebar = index.match(/<aside class="sidebar">[\s\S]*?<\/aside>/)[0];
  const pages = [...sidebar.matchAll(/data-page="([^"]+)">[\s\S]*?<span>([^<]+)<\/span>/g)].map((m) => [m[1], m[2]]);
  assert.deepEqual(pages, [['dags', 'DAGs'], ['runs', 'Run History'], ['monitoring', 'Monitoring'], ['observability', 'ML Observability'], ['settings', 'Settings']]);
  assert.doesNotMatch(sidebar, /SQL Explorer|data-page="sql"/);
  assert.match(index, /id="page-sql"/, 'SQL page itself is preserved');
  assert.match(sidebar, /class="side-bottom">[\s\S]*class="side-divider"[\s\S]*class="side-profile"[\s\S]*<b>Data Platform<\/b><small>Platform Team<\/small>[\s\S]*<form action="\/logout" method="post"><button class="nav signout"><svg[\s\S]*?<span>Sign out<\/span><\/button><\/form>\s*<\/div>\s*<\/aside>$/);
  assert.match(sidebar, /WELLNESS PET[\s\S]*Data Operations/);
  assert.doesNotMatch(sidebar, /Production|class="environment"/, 'environment moved out of the sidebar');
  assert.match(index, /<header>[\s\S]*<h1>Data Pipeline Operations<\/h1>[\s\S]*class="header-badges"><span class="env-badge"[^>]*><small>Environment<\/small><i aria-hidden="true"><\/i>Production<\/span>/);
  assert.match(index, /platform-shell\.css\?v=20261126-shell1/);
  for (const icon of sidebar.match(/<svg [^>]*>/g)) assert.match(icon, /width="(18|22)" height="(18|22)"[^>]*fill="none" stroke="currentColor"/);
  assert.match(index, /styles\.css\?v=20261126-load-result/);
  const css = fs.readFileSync(path.join(__dirname, '../app/static/styles.css'), 'utf8');
  const rule = css.match(/\.sidebar \{[\s\S]*?\n\}/)[0];
  assert.match(rule, /width: 220px/);
  assert.doesNotMatch(rule, /gradient/);
  assert.match(css, /\.nav \{[\s\S]*?font-weight: 500;/);
});

test('RAW → STG retry shows what will actually happen: failed vs blocked, checking vs loading', () => {
  const h = harness();
  const run = { dag_id: 'wph_raw_to_stg', tasks: [{ status: 'FAILED' }, ...Array(17).fill({ status: 'BLOCKED' })] };
  const label = h.evaluate(`retryButtonLabel(${JSON.stringify(run)})`);
  assert.equal(label.text, 'Retry 1 failed · re-check 17 blocked');
  assert.match(label.title, /checksum is unchanged are skipped without rewriting STG/);
  assert.equal(h.evaluate(`retryButtonLabel({dag_id:'wph_raw_to_stg',tasks:[{status:'FAILED'},{status:'SUCCESS'}]}).text`), 'Retry 1 failed');
  assert.equal(h.evaluate(`taskIsCheckOnly({status:'RUNNING',phase:'VALIDATE_LOAD',events:[{phase:'CHECKSUM',status:'SUCCESS',metadata:{unchanged:true}}]})`), true);
  assert.equal(h.evaluate(`taskIsCheckOnly({status:'RUNNING',phase:'VALIDATE_LOAD',events:[{phase:'CHECKSUM',status:'SUCCESS',metadata:{unchanged:false}}]})`), false);
  assert.equal(h.evaluate(`taskIsCheckOnly({status:'SKIPPED',events:[]})`), false);
  const summary = h.evaluate(`rawRetrySummaryHtml({dag_id:'wph_raw_to_stg',status:'SUCCESS',parent_run_id:'p',tasks:[{status:'SUCCESS'},...Array(17).fill({status:'SKIPPED'})]})`);
  assert.match(summary, /Reprocessed <b>1<\/b> · Unchanged \(skipped\) <b>17<\/b> · Retry of an earlier run/);
  assert.equal(h.evaluate(`rawRetrySummaryHtml({dag_id:'wph_stg_to_postgres',status:'SUCCESS',tasks:[{status:'SUCCESS'}]})`), '');
});

function harness() {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id))
      elements.set(id, {
        value: '',
        innerHTML: '',
        textContent: '',
        classList: { add() {}, remove() {}, toggle() {} },
        setAttribute() {},
        insertAdjacentHTML() {},
        open: false,
        showModal() { this.open = true; },
        close() { this.open = false; },
      });
    return elements.get(id);
  }
  const selectors = {
    '[data-auto-refresh]': [element('toggle')],
    '[data-refresh-state]': [element('refresh-label')],
    '[data-refresh-button]': [element('refresh-button')],
  };
  const timers = new Map();
  let sequence = 0;
  const api = { status: 'RUNNING', fail: false, calls: [] };
  const run = () => ({
    run_id: 'test-run',
    dag_id: 'wph_raw_to_stg',
    status: api.status,
    load_date: '2026-11-08',
    started_at: '2026-11-10T14:59:08Z',
    duration_ms: 1000,
    source_rows: 1,
    loaded_rows: 1,
    rejected_rows: 0,
    tasks: [{ task_id: 'customers', status: api.status, duration_ms: 1000 }],
  });
  const dag = () => ({
    dag_id: 'wph_raw_to_stg',
    enabled: true,
    description: 'Test DAG',
    tags: [],
    tasks: ['customers'],
    recent: [api.status],
    last_run: run(),
  });
  const context = vm.createContext({
    console,
    Intl,
    Date,
    URLSearchParams,
    AbortSignal,
    document: {
      getElementById: element,
      querySelector: () => null,
      querySelectorAll: (selector) => selectors[selector] || [],
    },
    window: {
      setTimeout(fn, ms) {
        const id = ++sequence;
        timers.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id) {
        timers.delete(id);
      },
    },
    fetch: async (url, options) => {
      api.calls.push({ url, options });
      if (api.fail) {
        api.fail = false;
        throw new Error('Network unavailable');
      }
      return {
        ok: true,
        json: async () =>
          url.startsWith('/api/monitoring')
            ? api.monitoring
            : url === '/api/warehouse'
              ? api.warehouse || {exists:false,tables:[]}
            : url === '/api/dags'
              ? [dag()]
              : [run()],
      };
    },
  });
  // Do not run application bootstrap; each test controls its own lifecycle.
  vm.runInContext(source.slice(0, source.lastIndexOf('\ninit()')), context);
  const evaluate = (code) => vm.runInContext(code, context);
  async function tick() {
    const id = evaluate('state.refreshTimer');
    assert(timers.has(id), 'auto-refresh timer should exist');
    const { fn } = timers.get(id);
    timers.delete(id);
    await fn();
  }
  const timerDelay = () => timers.get(evaluate('state.refreshTimer'))?.ms;
  return { element, api, evaluate, tick, context, timerDelay };
}

test('all auto-refresh pages poll every 15 seconds with a matching visible label', () => {
  const h = harness();
  for (const page of ['dags', 'detail']) {
    h.context.page = page;
    h.evaluate('state.currentPage=page; scheduleAutoRefresh(); updateRefreshControls();');
    assert.equal(h.timerDelay(), 15000);
    assert.match(h.element('refresh-label').textContent, /Every 15s/);
  }
});

test('DAG list refreshes RUNNING to SUCCESS without reloading browser', async () => {
  const h = harness();
  await h.evaluate('refreshCurrentPage()');
  assert.match(h.element('dagRows').innerHTML, /RUNNING/);
  h.api.status = 'SUCCESS';
  await h.tick();
  assert.match(h.element('dagRows').innerHTML, /SUCCESS/);
  assert.doesNotMatch(h.element('dagRows').innerHTML, /RUNNING/);
});

test('switch off stops polling while manual refresh remains available', async () => {
  const h = harness();
  await h.evaluate('refreshCurrentPage()');
  h.evaluate('setAutoRefresh(false)');
  assert.equal(h.evaluate('state.refreshTimer'), null);
  h.api.status = 'FAILED';
  await h.evaluate('refreshCurrentPage(true)');
  assert.match(h.element('dagRows').innerHTML, /FAILED/);
  assert.equal(h.evaluate('state.refreshTimer'), null);
});

test('polling recovers after a failed API request', async () => {
  const h = harness();
  h.api.fail = true;
  await h.evaluate('refreshCurrentPage()');
  assert.match(h.evaluate('state.refreshError'), /Network/);
  await h.tick();
  assert.equal(h.evaluate('state.refreshError'), '');
  assert(h.api.calls.every((call) => call.options.cache === 'no-store'));
});

test('completed detail run also updates the DAG list', async () => {
  const h = harness();
  await h.evaluate('refreshCurrentPage()');
  await h.evaluate("openDag('wph_raw_to_stg')");
  assert.match(h.element('dagDetail').innerHTML, /Auto-refresh/);
  h.api.status = 'SUCCESS';
  await h.tick();
  assert.equal(h.evaluate('state.activeRun.status'), 'SUCCESS');
  assert.match(h.element('dagRows').innerHTML, /SUCCESS/);
});

test('alerts show only a summary; details open the exact run and task', async () => {
  const h = harness();
  h.context.issue = {
    task_id: 'visits',
    phase: 'PREFLIGHT',
    message: "Schema mismatch for visits: unexpected=['brought_by_name']",
  };
  const compact = h.evaluate('issueHtml(issue, true)');
  assert.match(compact, /CSV columns do not match/);
  assert.doesNotMatch(compact, /How to fix|Technical details|brought_by_name/);
  assert.match(h.evaluate('issueHtml(issue)'), /brought_by_name/);
  h.evaluate(
    'openDag = async (...args) => { globalThis.opened = args; }; renderRunExplorer = () => {};',
  );
  await h.evaluate("openAlertDetails('wph_raw_to_stg', 'failed-run', 'visits')");
  assert.equal(
    JSON.stringify(h.context.opened),
    JSON.stringify(['wph_raw_to_stg', 'failed-run', 'visits']),
  );
  assert.equal(h.evaluate('state.inspectorTab'), 'logs');
});

test('only RUNNING gets the pulsing status light', () => {
  const h = harness();
  assert.match(h.evaluate("statusBadge('RUNNING')"), /--status-pulse-delay/);
  for (const status of ['SUCCESS', 'FAILED', 'BLOCKED', 'QUEUED', 'SKIPPED']) {
    assert.doesNotMatch(h.evaluate(`statusBadge('${status}')`), /--status-pulse-delay/);
  }
});

test('whole-file validation failures explain that nothing was loaded and retain row details', () => {
  const h = harness();
  h.context.issue = {
    task_id: 'species',
    phase: 'VALIDATE_LOAD',
    message:
      'Validation failed for species.csv: 1 invalid row(s) out of 2. No rows loaded; STG unchanged.\nRow 3 | column name | REQUIRED',
  };
  const compact = h.evaluate('issueHtml(issue,true)');
  assert.match(compact, /File validation failed/);
  assert.doesNotMatch(compact, /Row 3/);
  const full = h.evaluate('issueHtml(issue)');
  assert.match(full, /Row 3/);
  assert.match(full, /column name/);
  assert.match(full, /Previous STG output was not changed/);
});

test('Python code view has syntax colors and separate line numbers without altering code', () => {
  const h = harness();
  const prism = vm.createContext({});
  for (const name of ['prism-core.min.js', 'prism-python.min.js']) {
    vm.runInContext(
      fs.readFileSync(path.join(__dirname, '../app/static/vendor/prism', name), 'utf8'),
      prism,
    );
  }
  h.context.Prism = prism.Prism;
  h.context.fixture = {
    path: 'app/pipeline/tasks/raw_to_stg.py',
    code: '# ตรวจไฟล์\nfrom pathlib import Path\n\ndef load():\n    return "<script>alert(1)</script>"\n',
  };
  const html = h.evaluate('codeViewHtml(fixture)');
  assert.match(html, /token keyword/);
  assert.match(html, /token function/);
  assert.match(html, /token string/);
  assert.match(html, /source-line-numbers" aria-hidden="true"/);
  assert.doesNotMatch(html, /<script>alert/);
  const highlighted = html.match(/<code[^>]+>([\s\S]*)<\/code>/)[1];
  const restored = highlighted
    .replace(/<[^>]*>/g, '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
  assert.equal(restored, h.context.fixture.code);
});

test('Copy code copies only original source, not line numbers or highlighting markup', async () => {
  const h = harness();
  const original = 'def load():\n    return 1\n';
  h.element('sourceCode').textContent = original;
  let copied;
  h.context.navigator = {
    clipboard: {
      writeText: async (value) => {
        copied = value;
      },
    },
  };
  await h.evaluate('copySourceCode()');
  assert.equal(copied, original);
});

test('code view falls back to safely escaped plain text when highlighter is unavailable', () => {
  const h = harness();
  h.context.fixture = { path: '<unsafe>', code: 'print("<script>")' };
  const html = h.evaluate('codeViewHtml(fixture)');
  assert.match(html, /&lt;unsafe&gt;/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<unsafe>|<script>/);
});

function monitoringFixture() {
  const run = {
    run_id: 'latest',
    dag_id: 'wph_raw_to_stg',
    load_date: '2026-11-08',
    status: 'SUCCESS',
    reconciliation_status: 'PASSED',
    started_at: '2026-11-10T14:59:08Z',
    duration_ms: 114000,
    source_rows: 683,
    loaded_rows: 683,
    rejected_rows: 0,
    tasks: [{ task_id: 'customers', status: 'SUCCESS' }],
  };
  return {
    selected_load_date: '2026-11-08',
    visible_dags: ['wph_raw_to_stg', 'wph_stg_to_sqlite'],
    latest_by_dag: { wph_raw_to_stg: run },
    target_seconds: 60,
    runs: [run],
    current_tasks: [],
    active_alerts: [],
    task_counts: { queued: 0, running: 0, success: 1, failed: 0, blocked: 0, skipped: 0 },
  };
}

function warehouseFixture() {
  return {
    exists: true,
    tables: ['dim_date','dim_branch','dim_customer','dim_pet','dim_employee','dim_product',
      'fct_visits','fct_invoice_lines','fct_payments'].map((table) => ({
      table, rows: table === 'fct_visits' ? 88 : 8,
      last_verified_load: {
        source_dates: ['2026-09-02','2026-09-01','2026-09-02'],
        as_of_date: '2026-09-02', reconciliation_status: 'PASSED',
        actual_rows: table === 'fct_visits' ? 88 : 8,
        expected_rows: table === 'fct_visits' ? 88 : 8,
        run_id: 'verified-run',
      },
    })),
  };
}

test('status cards open a modal with bounded pages instead of scrolling the monitoring page', () => {
  const h = harness();
  h.context.monitor = {...monitoringFixture(), current_tasks:Array.from({length:61},(_,i)=>({task_id:`task_${i}`,dag_id:'wph_raw_to_stg',load_date:'2026-11-08',run_id:`run_${i}`,status:i===60?'SKIPPED':'SUCCESS'}))};
  h.evaluate("state.monitorData=monitor;renderMonitoring(monitor);setMonitorTaskFilter('SUCCESS')");
  assert.equal(h.element('monitorTaskDialog').open, true);
  assert.match(h.element('monitorTaskDialogScope').textContent, /61 task-date/);
  assert.equal((h.element('monitorTaskDialogBody').innerHTML.match(/Details \/ Logs →/g)||[]).length,25);
  assert.match(h.element('monitorTaskDialogFooter').innerHTML,/Showing 1–25 of 61/);
  assert.doesNotMatch(h.element('monitorContent').innerHTML,/monitorTaskPanel/);
  assert.match(h.element('monitorContent').innerHTML,/aria-haspopup="dialog"/);
  h.evaluate('pageMonitorTasks(2)');
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/task_60/);
  assert.match(h.element('monitorTaskDialogFooter').innerHTML,/Showing 51–61/);
  h.evaluate("searchMonitorTasks('task_60')");
  assert.match(h.element('monitorTaskDialogFooter').innerHTML,/Showing 1–1 of 1/);
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/SKIPPED/);
  assert.equal(h.api.calls.length,0,'Opening/searching/paging must not submit jobs');
  h.evaluate('closeMonitorTasks()');
  assert.equal(h.element('monitorTaskDialog').open,false);
});

test('each status popup filters exact states, escapes source values and shows empty states', () => {
  const h = harness();
  h.context.monitor = {...monitoringFixture(),current_tasks:['QUEUED','RUNNING','SUCCESS','FAILED','BLOCKED'].map(status=>({task_id:`<${status}>`,dag_id:'wph_raw_to_stg',status}))};
  h.evaluate('state.monitorData=monitor');
  for(const status of ['QUEUED','RUNNING','SUCCESS','FAILED']) {
    h.evaluate(`setMonitorTaskFilter('${status}')`);
    assert.equal((h.element('monitorTaskDialogBody').innerHTML.match(/Details \/ Logs →/g)||[]).length,1);
    assert.match(h.element('monitorTaskDialogBody').innerHTML,new RegExp(`&lt;${status}&gt;`));
    assert.doesNotMatch(h.element('monitorTaskDialogBody').innerHTML,/<BLOCKED>/);
  }
  h.evaluate("searchMonitorTasks('missing')");
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/No tasks match/);
});

test('task Details and Logs stay inside the popup and Back retains its list filters', async () => {
  const h = harness();
  h.context.monitor={...monitoringFixture(),current_tasks:[{task_id:'customers',run_id:'r1',dag_id:'wph_raw_to_stg',status:'FAILED',load_date:'2026-11-08'}]};
  h.context.detailRun={run_id:'r1',dag_id:'wph_raw_to_stg',load_date:'2026-11-08',tasks:[{task_id:'customers',status:'FAILED',phase:'PREFLIGHT',message:'Schema mismatch',source_rows:0,events:[{phase:'PREFLIGHT',status:'FAILED',message:'bad header'}]}]};
  h.evaluate("state.currentPage='monitoring';state.monitorData=monitor;api=async(path)=>{if(path!='/api/runs/r1')throw Error('Unexpected request');return detailRun};setMonitorTaskFilter('FAILED');searchMonitorTasks('customers')");
  await h.evaluate('openMonitorTask(0)');
  assert.equal(h.evaluate('state.currentPage'),'monitoring');
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/Step log/);
  h.evaluate("setMonitorTaskDetailTab('details')");
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/Source path/);
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/Re-run this task/);
  h.evaluate('backToMonitorTasks()');
  assert.equal(h.evaluate('state.monitorTaskSearch'),'customers');
  assert.equal(h.element('monitorTaskDialogControls').hidden,false);
});

test('closing popup discards late task responses and shows API errors without losing the list', async () => {
  const h = harness();
  h.context.monitor={...monitoringFixture(),current_tasks:[{task_id:'customers',run_id:'r1',status:'RUNNING'}]};
  h.evaluate("state.monitorData=monitor;api=()=>new Promise(resolve=>{globalThis.resolvePopup=resolve});setMonitorTaskFilter('RUNNING')");
  const pending=h.evaluate('openMonitorTask(0)');
  h.evaluate("closeMonitorTasks();resolvePopup({tasks:[{task_id:'customers',status:'RUNNING'}]})");
  await pending;
  assert.equal(h.evaluate('state.monitorTaskDetail'),null);
  h.evaluate("api=async()=>{throw Error('Network unavailable')};setMonitorTaskFilter('RUNNING')");
  await h.evaluate('openMonitorTask(0)');
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/Could not load task: Network unavailable/);
  assert.match(h.element('monitorTaskDialogBody').innerHTML,/Back to tasks/);
});

test('warehouse coverage shows all nine tables and two source dates, not run or dim_date counts', () => {
  const h = harness();
  h.context.monitor = {...monitoringFixture(), warehouse:warehouseFixture(), selected_load_date:'2026-09-02'};
  const html = h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.match(html,/2026-09-01 → 2026-09-02/);
  assert.match(html,/2 source dates loaded/);
  assert.match(html,/9 \/ 9/);
  assert.equal((html.match(/class="coverage-kind"/g)||[]).length,9);
  assert.equal((html.match(/coverage-check verified/g)||[]).length,9);
  assert.match(html,/>fct_visits<\/b>/);
  assert.match(html,/>88<\/td>/);
  assert.match(html,/openDag\('wph_stg_to_postgres'\)/);
  assert.match(html,/openAlertDetails\('wph_stg_to_postgres','verified-run','fct_visits'\)/);
  assert.doesNotMatch(html,/Source vs STG|8 source dates|NaN|undefined/);
});

test('warehouse coverage flags lagging tables without pretending current data is a historical snapshot', () => {
  const h = harness();
  h.context.monitor = {...monitoringFixture(), warehouse:warehouseFixture(), selected_load_date:'2026-09-03'};
  let html = h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.equal((html.match(/coverage-check warning/g)||[]).length,9);
  assert.match(html,/9 behind selected date 2026-09-03/);
  assert.match(html,/Current Supabase PostgreSQL, not a historical snapshot/);
  h.context.monitor.selected_load_date='2026-09-01';
  html = h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.match(html,/2026-09-02/); // Current cutoff must not be silently rewound.
  assert.doesNotMatch(html,/Behind selected date/);
});

test('mixed cutoffs and failed attempts retain the last verified data and link the failing task log', () => {
  const h = harness();
  const warehouse = warehouseFixture();
  const visits = warehouse.tables.find((item)=>item.table==='fct_visits');
  visits.last_verified_load.source_dates=['2026-09-01'];
  visits.last_verified_load.as_of_date='2026-09-01';
  h.context.monitor = {...monitoringFixture(),warehouse,selected_load_date:'2026-09-02',
    current_tasks:[{dag_id:'wph_stg_to_postgres',task_id:'fct_visits',run_id:'failed-retry',status:'FAILED'}]};
  const html=h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.match(html,/different or unverified coverage/);
  assert.match(html,/1 behind selected date/);
  assert.match(html,/Latest attempt: failed/);
  assert.match(html,/openAlertDetails\('wph_stg_to_postgres','failed-retry','fct_visits'\)/);
});

test('empty, missing or count-mismatched tables are not shown as verified', () => {
  const h=harness();
  h.context.monitor={...monitoringFixture(),warehouse:{exists:false,tables:[]}};
  let html=h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.match(html,/No verified DWH load yet/);
  assert.match(html,/0 \/ 9/);
  assert.equal((html.match(/coverage-check idle/g)||[]).length,9);
  const warehouse=warehouseFixture();
  warehouse.tables[0].rows=9;
  warehouse.tables[1].last_verified_load=null;
  h.context.monitor.warehouse=warehouse;
  html=h.evaluate('monitorWarehouseCoverage(monitor)');
  assert.match(html,/7 \/ 9/);
  assert.match(html,/Check required/);
  assert.match(html,/Not loaded/);
});

test('monitoring refresh reads warehouse counts separately and preserves coverage with a RAW-only filter', async()=>{
  const h=harness();
  h.api.monitoring={...monitoringFixture(),visible_dags:['wph_raw_to_stg']};
  h.api.warehouse=warehouseFixture();
  h.element('monitorDag').value='wph_raw_to_stg';
  h.evaluate("state.currentPage='monitoring'");
  await h.evaluate('loadMonitoring()');
  assert(h.api.calls.some((call)=>call.url==='/api/warehouse'));
  assert.match(h.element('monitorContent').innerHTML,/9 \/ 9/);
  assert.match(h.element('monitorContent').innerHTML,/fct_visits/);
});

test('warehouse API failure is visible without losing run monitoring or Alert Log',async()=>{
  const h=harness();
  h.context.monitor=monitoringFixture();
  h.evaluate("state.currentPage='monitoring';api=async(path)=>{if(path.startsWith('/api/monitoring'))return monitor;throw Error('Status unavailable');}");
  await h.evaluate('loadMonitoring()');
  const html=h.element('monitorContent').innerHTML;
  assert.match(html,/DWH status could not be read/);
  assert.match(html,/Alert Log/);
  assert.match(html,/DAG runs/);
  assert.doesNotMatch(html,/coverage-check verified/);
});

test('monitoring shows three stages and one history table with diagnostics collapsed', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.visible_dags.push('wph_stg_to_postgres', 'wph_crm_daily_ops', 'wph_pet_model_score', 'wph_full_pipeline');
  h.context.monitor.latest_by_dag.wph_stg_to_postgres = {...h.context.monitor.runs[0], run_id:'warehouse', dag_id:'wph_stg_to_postgres'};
  h.evaluate('renderMonitoring(monitor)');
  const html = h.element('monitorContent').innerHTML;
  assert.match(html, /DWH Load Coverage/);
  assert.doesNotMatch(html, /Source vs STG|monitor-volume/);
  assert.match(html, /Not run in this range: CRM daily operations/);
  assert.equal((html.match(/<article class="panel monitor-run-card"/g)||[]).length, 2);
  assert.equal((html.match(/<h3>Run History<\/h3>/g)||[]).length, 1);
  assert.match(html, /Details &amp; logs/);
  assert.doesNotMatch(html, /monitor-disclosure" open|Over target by 54 sec/);
  assert.match(html, /Alert Log/);
  assert.match(html, /monitor-median-line/);
  assert.match(html, /Median duration \(per DAG\)/);
  assert.doesNotMatch(html, /monitor-target-line|Target 60 sec|DAG target 60s/);
  assert.doesNotMatch(html, /[\u0e00-\u0e7f]/);
  assert.doesNotMatch(html, /Success rate|Latest batch|WAITING|Slowest Entities|15\.0 min/);
});

test('missing duration is not treated as a KPI pass; slow success is not called failed', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  const card = h.evaluate(
    "monitorRunCard('RAW → STG', monitor.latest_by_dag.wph_raw_to_stg)",
  );
  assert.match(card, /status SUCCESS/);
  assert.match(h.evaluate('monitorTimeKpi(monitor.latest_by_dag.wph_raw_to_stg,60)'), /Over target/);
  assert.doesNotMatch(card, /status FAILED/);
  assert.match(h.evaluate('monitorTimeKpi(null,60)'), /Not timed yet/);
  h.context.noTime = { status: 'SUCCESS', duration_ms: null };
  assert.match(h.evaluate('monitorTimeKpi(noTime,60)'), /Duration unavailable/);
});

test('monitoring opens the selected run in a modal and reveals logs on request', async () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.runs[0].tasks[0].message = 'Specific task log';
  h.evaluate("api=async(path)=>{if(path!=='/api/runs/latest')throw Error('Wrong run');return monitor.runs[0];}");
  h.evaluate('renderMonitoring(monitor)');
  assert.doesNotMatch(h.element('monitorContent').innerHTML, /Specific task log/);
  await h.evaluate("openMonitorRun('latest')");
  assert.equal(h.element('monitorRunDialog').open,true);
  assert.doesNotMatch(h.element('monitorRunDialogBody').innerHTML, /monitor-run-logs" open/);
  await h.evaluate("openMonitorRun('latest', true)");
  assert.match(h.element('monitorRunDialogBody').innerHTML, /monitor-run-logs" open/);
  assert.match(h.element('monitorRunDialogBody').innerHTML, /Specific task log/);
});

test('DAG chart filter changes only chart lines, median and legend and makes no API writes', () => {
  const h=harness();
  h.context.monitor=monitoringFixture();
  h.context.monitor.history_runs=[
    {dag_id:'wph_stg_to_sqlite',run_id:'dwh',status:'SUCCESS',duration_ms:100000,started_at:'2026-11-15T10:00:00Z'},
    {dag_id:'wph_raw_to_stg',run_id:'raw2',status:'SUCCESS',duration_ms:2000,started_at:'2026-11-15T09:00:00Z'},
    {dag_id:'wph_raw_to_stg',run_id:'raw1',status:'SUCCESS',duration_ms:4000,started_at:'2026-11-15T08:00:00Z'},
  ];
  h.evaluate('state.monitorData=monitor');
  let html=h.evaluate('monitorDurationPanel(monitor)');
  assert.match(html,/aria-label="Run duration DAG"/);
  assert.match(html,/>All DAGs<\/option>/);
  h.evaluate("setMonitorRunDurationDag('wph_raw_to_stg')");
  html=h.evaluate('monitorDurationPanel(monitor)');
  assert.match(html,/RAW → STG Median 3s/);
  assert.match(html,/data-dag="wph_raw_to_stg"/);
  assert.doesNotMatch(html,/data-dag="wph_stg_to_sqlite"|STG → SQLite Median|class="mart"/);
  assert.match(h.element('monitorContent').innerHTML,/<h3>wph_raw_to_stg<\/h3>/,'Chart filtering does not change latest executions');
  h.evaluate("setMonitorRunDurationDag('wph_stg_to_sqlite')");
  html=h.evaluate('monitorDurationPanel(monitor)');
  assert.match(html,/STG → SQLite Median 100s/);
  assert.doesNotMatch(html,/data-dag="wph_raw_to_stg"|class="raw"/);
  h.evaluate("setMonitorRunDurationDag('')");
  assert.match(h.evaluate('monitorDurationPanel(monitor)'),/data-dag="wph_raw_to_stg"/);
  assert.equal(h.api.calls.length,0);
});

test('DAG chart selection survives redraws but respects page-wide DAG filters and empty history', () => {
  const h=harness();
  h.context.monitor=monitoringFixture();
  h.evaluate("state.monitorData=monitor;setMonitorRunDurationDag('wph_stg_to_sqlite')");
  h.evaluate('renderMonitoring(monitor)');
  assert.equal(h.evaluate('state.monitorRunDurationDag'),'wph_stg_to_sqlite');
  assert.match(h.evaluate('monitorDurationChart(monitor).chart'),/No completed runs/);
  h.context.monitor.visible_dags=['wph_raw_to_stg'];
  h.evaluate('renderMonitoring(monitor)');
  assert.equal(h.evaluate('state.monitorRunDurationDag'),'');
  assert.doesNotMatch(h.evaluate('monitorDurationPanel(monitor)'),/value="wph_stg_to_sqlite"/);
  h.evaluate("setMonitorRunDurationDag('invalid')");
  assert.equal(h.evaluate('state.monitorRunDurationDag'),'');
});

test('stage cards distinguish completed tasks from merely present tasks and explain failed work', () => {
  const h = harness();
  h.context.run = {...monitoringFixture().latest_by_dag.wph_raw_to_stg,status:'FAILED',tasks:[{task_id:'customers',status:'SUCCESS'},{task_id:'pets',status:'FAILED'},{task_id:'visits',status:'BLOCKED'}]};
  const html = h.evaluate("monitorRunCard('wph_raw_to_stg',run,60)");
  assert.match(html,/1 failed · 1 blocked/);
  assert.match(html,/Requested load date/);
  assert.match(html,/Started at · Bangkok/);
  assert.match(html,/Duration/);
  assert.match(html,/View details/);
  assert.doesNotMatch(html,/Details &amp; logs|run-technical/);
});

test('DWH card shows the requested run date without current warehouse coverage', () => {
  const h=harness();
  h.context.warehouse=warehouseFixture();
  h.context.run={...monitoringFixture().latest_by_dag.wph_raw_to_stg,dag_id:'wph_stg_to_sqlite',load_date:'2026-08-31',duration_ms:1724412,tasks:warehouseFixture().tables.map(t=>({task_id:t.table,status:'SUCCESS'}))};
  const html=h.evaluate("monitorRunCard('wph_stg_to_sqlite',run,60,warehouse)");
  assert.match(html,/9 of 9 tasks completed or unchanged/);
  assert.doesNotMatch(html,/Current warehouse data|source dates combined/);
  assert.match(html,/Requested load date<\/dt><dd>2026-08-31/);
  assert.match(html,/28 min 44 sec/);
  assert.doesNotMatch(html,/monitor-time-tag over/);
});

test('active and unchanged stage cards do not pretend new output has completed', () => {
  const h=harness();
  h.context.run={...monitoringFixture().latest_by_dag.wph_raw_to_stg,status:'RUNNING',tasks:[{status:'RUNNING'},{status:'QUEUED'}]};
  let html=h.evaluate("monitorRunCard('wph_raw_to_stg',run,60)");
  assert.match(html,/Execution in progress/);
  h.context.run.status='SUCCESS';
  h.context.run.tasks=[{status:'SKIPPED'},{status:'SKIPPED'}];
  html=h.evaluate("monitorRunCard('wph_raw_to_stg',run,60)");
  assert.match(html,/Unchanged · Existing output reused/);
  assert.doesNotMatch(html,/source rows checked/);
});

test('Monitoring is manual-only while DAG auto-refresh remains enabled', async () => {
  const h = harness();
  h.api.monitoring = monitoringFixture();
  h.evaluate("state.currentPage='monitoring'");
  await h.evaluate('refreshCurrentPage()');
  assert.match(h.element('monitorContent').innerHTML, /DWH Load Coverage/);
  h.api.monitoring.task_counts.running = 2;
  assert.equal(h.evaluate('state.refreshTimer'), null);
  assert.equal(h.evaluate('state.autoRefresh'), true);
  assert.doesNotMatch(h.evaluate('refreshControlsHtml(false)'), /Auto-refresh|data-auto-refresh/);
  assert.match(h.evaluate('refreshControlsHtml(false)'), /Refresh/);
  assert.match(h.element('refresh-label').textContent, /Manual refresh/);
  await h.evaluate('refreshCurrentPage(true)');
  assert.equal(h.evaluate('state.monitorData.task_counts.running'), 2);
  assert.equal(h.evaluate('state.refreshTimer'), null);
  assert(h.api.calls.every((call) => call.url.startsWith('/api/monitoring') || call.url === '/api/warehouse'));
});

test('retry from Monitoring opens the new run without relying on a previously opened DAG', async () => {
  const h = harness();
  h.evaluate(
    "api=async()=>({dag_id:'wph_raw_to_stg',run_id:'retry-run'});openDag=async(...args)=>{globalThis.opened=args;};",
  );
  await h.evaluate("retryTask('failed-run','customers')");
  assert.equal(
    JSON.stringify(h.context.opened),
    JSON.stringify(['wph_raw_to_stg', 'retry-run', 'customers']),
  );
});

test('Alert Log retains resolved failures and defaults to All alerts with View log', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.alert_history = [
    {
      task_id: 'active-task',
      dag_id: 'wph_raw_to_stg',
      run_id: 'new-failure',
      status: 'FAILED',
      resolution: 'ACTIVE',
      started_at: '2026-11-10T10:00:00Z',
      phase: 'PREFLIGHT',
      message: 'Header-only or empty source',
    },
    {
      task_id: 'resolved-task',
      dag_id: 'wph_raw_to_stg',
      run_id: 'old-failure',
      status: 'FAILED',
      resolution: 'RESOLVED',
      started_at: '2026-11-10T09:00:00Z',
      phase: 'PREFLIGHT',
      message: 'Header-only or empty source',
    },
    {
      task_id: 'blocked-task',
      dag_id: 'wph_raw_to_stg',
      run_id: 'old-failure',
      status: 'BLOCKED',
      resolution: 'RESOLVED',
      started_at: '2026-11-10T09:00:00Z',
      phase: 'DEPENDENCY',
      message: 'Blocked by incomplete dependencies',
    },
  ];
  const html = h.evaluate('monitorAlertLog(monitor)');
  assert.match(html, /Alert Log/);
  assert.match(html, /resolved-task/);
  assert.match(html, /active-task/);
  assert.doesNotMatch(html, /blocked-task/);
  assert.equal((html.match(/>View log<\/button>/g) || []).length, 2);
  assert.equal((html.match(/>Retry task<\/button>/g) || []).length, 1);
  assert.match(html, /All alerts/);
  assert.match(html, /RESOLVED/);
  h.evaluate("state.monitorAlertTab='active'");
  const active = h.evaluate('monitorAlertLog(monitor)');
  assert.match(active, /active-task/);
  assert.doesNotMatch(active, /resolved-task/);
  h.evaluate("state.monitorAlertTab='all';state.monitorIncludeBlocked=true");
  assert.match(h.evaluate('monitorAlertLog(monitor)'), /blocked-task/);
});

test('Alert Log paginates history instead of dropping old failure events', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.alert_history = Array.from({ length: 12 }, (_, index) => ({
    task_id: `history-task-${index}`,
    dag_id: 'wph_raw_to_stg',
    run_id: `old-run-${index}`,
    status: 'FAILED',
    resolution: 'RESOLVED',
    phase: 'PREFLIGHT',
    message: 'Header-only or empty source',
    started_at: '2026-11-10T09:00:00Z',
  }));
  const first = h.evaluate('monitorAlertLog(monitor)');
  assert.match(first, /Showing 1–10 of 12/);
  h.evaluate('state.monitorAlertPage=1');
  const second = h.evaluate('monitorAlertLog(monitor)');
  assert.match(second, /history-task-11/);
  assert.match(second, /Showing 11–12 of 12/);
});

test('DAG and task histories share fixed chart height, margins and one-to-one SVG scale', () => {
  const h=harness();
  h.element('monitorContent').clientWidth=1246;
  h.evaluate("state.currentPage='monitoring'");
  const small=h.evaluate('durationChartLayout(9)');
  const large=h.evaluate('durationChartLayout(50)');
  assert.equal(small.height,340);
  assert.equal(large.height,340);
  for(const key of ['left','top','bottom'])assert.equal(small[key],large[key]);
  assert.equal(small.width,1204);
  assert.equal(h.evaluate('durationChartLayout(20).width'),small.width);
  assert(large.width>small.width,'More runs add scroll width instead of scaling text');
  h.context.monitor=taskDurationFixture();
  for (const expression of ['monitorDurationChart(monitor).chart',"allTaskDurationLines(monitor.task_duration_history,['customers'])"]) {
    const html=h.evaluate(expression);
    const view=html.match(/viewBox="0 0 (\d+) (\d+)"/);
    assert.match(html,new RegExp(`style="width:${view[1]}px;height:${view[2]}px"`));
    assert.equal(Number(view[2]),340);
    assert.match(html,/monitor-history-chart/);
    assert.match(html,/monitor-median-line/);
  }
});

test('duration chart layout adapts to viewport and long history without changing typography scale',()=>{
  const h=harness();
  h.element('monitorContent').clientWidth=1800;
  h.evaluate("state.currentPage='monitoring'");
  assert.equal(h.evaluate('durationChartLayout(10).width'),1758);
  h.element('monitorContent').clientWidth=400;
  assert.equal(h.evaluate('durationChartLayout(10).width'),760);
  assert.equal(h.evaluate('durationChartLayout(50).height'),340);
  assert(h.evaluate('durationChartLayout(50).width')>=3000);
  const css=fs.readFileSync(path.join(__dirname,'../app/static/styles.css'),'utf8');
  assert.match(css,/\.monitor-duration-chart\.monitor-history-chart text\s*\{\s*font-size: 12px/);
});

function taskDurationFixture() {
  const data = monitoringFixture();
  data.tasks_by_dag = {
    wph_raw_to_stg: ['customers', 'pets', 'visits'],
    wph_stg_to_sqlite: ['fct_visits'],
  };
  data.task_duration_history = [
    ['raw-new', 'customers', 2200, 'SUCCESS', '10:02'],
    ['raw-new', 'pets', 0, 'SKIPPED', '10:02'],
    ['raw-old', 'customers', 1300, 'FAILED', '10:00'],
    ['raw-old', 'pets', 900, 'SUCCESS', '10:00'],
  ].map(([run_id, task_id, duration_ms, status, clock]) => ({
    run_id,
    task_id,
    duration_ms,
    status,
    dag_id: 'wph_raw_to_stg',
    run_started_at: `2026-11-10T${clock}:00Z`,
    started_at: `2026-11-10T${clock}:01Z`,
    attempt: 1,
  }));
  data.task_duration_history.push({
    dag_id: 'wph_stg_to_sqlite',
    run_id: 'mart',
    task_id: 'fct_visits',
    status: 'SUCCESS',
    duration_ms: 4800,
    attempt: 1,
    started_at: '2026-11-10T10:03:01Z',
    run_started_at: '2026-11-10T10:03:00Z',
  });
  return data;
}

test('duration switch compares tasks within one DAG and preserves Alert Log', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.evaluate('state.monitorData=monitor;renderMonitoring(monitor)');
  assert.match(h.element('monitorContent').innerHTML, /DAG runs/);
  h.evaluate("setMonitorDurationMode('task')");
  const html = h.element('monitorContent').innerHTML;
  assert.match(html, /Task Duration History/);
  assert.match(html, /Duration DAG/);
  assert.match(html, /Duration task/);
  assert.match(html, /All tasks/);
  assert.doesNotMatch(html, /Median duration by task|Median per task/);
  assert.match(html, /Alert Log/);
  assert.match(html, /value="" selected>All tasks/);
  assert.match(html, /skipped excluded/);
  assert.match(html, /One color per task/);
  assert.match(html, /monitor-median-line/);
  assert.doesNotMatch(html, /Task target/);
  assert.doesNotMatch(html, /[\u0e00-\u0e7f]/);
  assert.equal(
    h.evaluate(
      '(monitorTaskDurationChart(monitor).match(/class="monitor-task-series"/g)||[]).length',
    ),
    3,
  );
  h.evaluate("setMonitorDurationTask('customers')");
  const oneTask = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(oneTask, /2\.2s/);
  assert.match(oneTask, /Median 1\.75s/);
  assert.equal((oneTask.match(/class="monitor-task-series"/g) || []).length, 1);
  assert.equal((oneTask.match(/class="monitor-task-point"/g) || []).length, 2);
  assert.doesNotMatch(oneTask, /monitor-task-bar|One bar per run|individual bars/);
  assert.match(oneTask, /openDag\('wph_raw_to_stg','raw-old','customers'\)/);
  assert.doesNotMatch(oneTask, /','pets'|fct_visits/);
  h.evaluate("setMonitorDurationMode('dag')");
  assert.match(h.element('monitorContent').innerHTML, /monitor-median-line/);
});

test('duration DAG selector resets task selection and global DAG filters constrain choices', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.evaluate(
    "state.monitorData=monitor;setMonitorDurationMode('task');setMonitorDurationTask('customers');setMonitorDurationDag('wph_stg_to_sqlite')",
  );
  assert.equal(h.evaluate('state.monitorDurationTask'), '');
  const mart = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(mart, /openDag\('wph_stg_to_sqlite','mart','fct_visits'\)/);
  h.evaluate("setMonitorDurationTask('fct_visits')");
  assert.match(
    h.evaluate('monitorTaskDurationChart(monitor)'),
    /openDag\('wph_stg_to_sqlite','mart','fct_visits'\)/,
  );
  assert.doesNotMatch(mart, /customers|pets/);
  h.context.monitor.visible_dags = ['wph_raw_to_stg'];
  h.evaluate('renderMonitoring(monitor)');
  assert.equal(h.evaluate('state.monitorDurationDag'), 'wph_raw_to_stg');
  assert.doesNotMatch(
    h.evaluate('monitorDurationPanel(monitor)'),
    /option value="wph_stg_to_sqlite"/,
  );
});

test('duration selection survives refresh and empty tasks do not invent zero-duration results', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.evaluate(
    "state.monitorData=monitor;setMonitorDurationMode('task');setMonitorDurationTask('customers');renderMonitoring(monitor)",
  );
  assert.equal(h.evaluate('state.monitorDurationTask'), 'customers');
  assert.match(h.evaluate('monitorDurationPanel(monitor)'), /value="customers" selected/);
  h.evaluate("setMonitorDurationTask('visits')");
  assert.match(h.evaluate('monitorTaskDurationChart(monitor)'), /No measured task runs/);
  assert.doesNotMatch(h.evaluate('monitorTaskDurationChart(monitor)'), /<svg|<circle/);
});

test('single-task lines use the true median and skipped checks never alter the baseline', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.evaluate(
    "state.monitorData=monitor;setMonitorDurationMode('task');setMonitorDurationTask('pets')",
  );
  const html = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(html, /Median 0\.9s/);
  assert.match(html, /<b>1<\/b> skipped excluded/);
  h.evaluate('setMonitorIncludeSkipped(true)');
  assert.match(h.evaluate('monitorTaskDurationChart(monitor)'), /0s · SKIPPED/);
  assert.match(h.evaluate('monitorTaskDurationChart(monitor)'), /Median 0\.9s/);
  assert.doesNotMatch(
    h.evaluate('monitorTaskDurationChart(monitor)'),
    /over target|Task target|SLA failure/,
  );
});

test('N/A historical attempts remain inspectable without being plotted at zero', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.context.monitor.task_duration_history.push({
    ...h.context.monitor.task_duration_history[0],
    run_id: 'untimed',
    duration_ms: null,
    status: 'FAILED',
  });
  h.evaluate("state.monitorData=monitor;setMonitorDurationMode('task')");
  h.evaluate("setMonitorDurationTask('customers')");
  const html = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(html, /1 historical attempts: N\/A timing/);
  assert.match(html, /openDag\('wph_raw_to_stg','untimed','customers'\)/);
  assert.equal((html.match(/class="monitor-task-point"/g) || []).length, 2);
});

test('history controls preserve inclusive From-To filters for all monitoring data', async () => {
  const h = harness();
  h.api.monitoring = taskDurationFixture();
  h.element('monitorDateFrom').value = '2026-09-01';
  h.element('monitorDateTo').value = '2026-11-08';
  h.evaluate("state.currentPage='monitoring'");
  await h.evaluate("setMonitorHistory('all',50)");
  const url = h.api.calls.filter((call) => call.url.startsWith('/api/monitoring')).at(-1).url;
  assert.match(url, /history_scope=all/);
  assert.match(url, /history_limit=50/);
  assert.match(url, /date_scope=range/);
  assert.match(url, /date_from=2026-09-01/);
  assert.match(url, /date_to=2026-11-08/);
  assert.doesNotMatch(url, /[?&]load_date=/);
});

test('range labels and alerts distinguish data dates from execution time', () => {
  const h = harness();
  h.context.monitor = {...monitoringFixture(),date_scope:'range',date_from:'2026-09-01',date_to:'2026-11-08',matched_load_dates:['2026-09-01','2026-11-08']};
  h.evaluate('renderMonitoring(monitor)');
  const html = h.element('monitorContent').innerHTML;
  assert.match(html, /2026-09-01 → 2026-11-08 \(inclusive\)/);
  assert.match(html, /<th>Load date<\/th><th>Executed at<\/th>/);
  assert.match(html, /Failure events in the selected load-date range/);
  assert.doesNotMatch(html, /aria-label="Chart history scope"/);
});

test('All dates clears both bounds and resets alert pagination', async () => {
  const h = harness();
  h.api.monitoring = taskDurationFixture();
  h.element('monitorDateFrom').value='2026-09-01';
  h.element('monitorDateTo').value='2026-11-08';
  h.evaluate("state.currentPage='monitoring';state.monitorAlertPage=4");
  await h.evaluate('monitorAllDates()');
  assert.equal(h.evaluate('state.monitorAlertPage'), 0);
  const url = h.api.calls.filter(call=>call.url.startsWith('/api/monitoring')).at(-1).url;
  assert.match(url, /date_scope=range/);
  assert.doesNotMatch(url, /date_from=|date_to=|load_date=/);
});

test('reversed range does not send a monitoring request', async () => {
  const h = harness();
  h.element('monitorDateFrom').value='2026-11-09';
  h.element('monitorDateTo').value='2026-11-08';
  await h.evaluate('loadMonitoring()');
  assert.equal(h.api.calls.length, 0);
});

test('step log shows real event times and counts; legacy task logs explicitly say no events', () => {
  const h = harness();
  h.context.task = {
    events: [
      {
        phase: 'CHECK_SCHEMA',
        status: 'SUCCESS',
        occurred_at: '2026-11-10T10:00:00Z',
        duration_ms: 150,
        metadata: { source_rows: 12 },
      },
    ],
  };
  const log = h.evaluate('taskStepLog(task)');
  assert.match(log, /CHECK_SCHEMA/);
  assert.match(log, /source_rows: 12/);
  assert.match(h.evaluate('taskStepLog({})'), /No step events were recorded/);
});

test('50-run DAG line chart scrolls and keeps a clickable point per run', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.history_limit = 50;
  h.context.monitor.history_runs = Array.from({ length: 50 }, (_, n) => ({
    ...h.context.monitor.runs[0],
    run_id: 'run-' + n,
  }));
  const html = h.evaluate('monitorDurationChart(monitor).chart');
  assert.match(html, /monitor-chart-scroll/);
  assert.doesNotMatch(html, /width="-/);
  assert.equal((html.match(/class="monitor-dag-point"/g) || []).length, 50);
  assert.doesNotMatch(html, /monitor-duration-bar|NaN/);
});

test('median uses the middle sample or the mean of two middle samples, not the average', () => {
  const h = harness();
  h.context.attempts = [1000, 2000, 100000].map((duration_ms) => ({
    duration_ms,
    status: 'SUCCESS',
  }));
  assert.equal(h.evaluate('medianDurationMs(attempts)'), 2000);
  h.context.attempts = [1300, 2200].map((duration_ms) => ({ duration_ms, status: 'SUCCESS' }));
  assert.equal(h.evaluate('medianDurationMs(attempts)'), 1750);
  h.context.attempts.push(
    { duration_ms: 0, status: 'SKIPPED' },
    { duration_ms: null, status: 'FAILED' },
    { duration_ms: 10, status: 'BLOCKED' },
  );
  assert.equal(h.evaluate('medianDurationMs(attempts)'), 1750);
  assert.equal(h.evaluate('medianDurationMs([])'), null);
  assert.equal(h.evaluate("medianDurationMs([{duration_ms:0,status:'SUCCESS'}])"), 0);
});

test('task mode defaults to all tasks, with multiple colored series and clickable run points', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.evaluate("state.monitorData=monitor;setMonitorDurationMode('task')");
  assert.equal(h.evaluate('state.monitorDurationTask'), '');
  const all = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.equal((all.match(/class="monitor-task-series"/g) || []).length, 3);
  assert.equal((all.match(/class="monitor-task-point"/g) || []).length, 3);
  assert(all.indexOf("'raw-old','customers'") < all.indexOf("'raw-new','customers'"));
  assert.match(all, /data-task="customers"/);
  assert.match(all, /data-task="pets"/);
  assert.match(all, /Overall median 1\.3s/);
  assert.match(all, /monitor-median-line/);
  assert.doesNotMatch(all, /monitor-task-bar|monitor-task-summary|monitor-task-median-bar|fct_visits/);
  assert.match(all, /Queued duration is not recorded/);
});

test('selecting a legend task keeps one line and its own median, with the same series color', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.context.monitor.tasks_by_dag.wph_raw_to_stg.unshift('aaa_no_history');
  h.evaluate("state.monitorData=monitor;setMonitorDurationMode('task')");
  assert.equal(h.evaluate('state.monitorDurationTask'), '');
  const all = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(all, /setMonitorDurationTask\('pets'\)/);
  const petColor = all.match(/data-task="pets"><path[^>]+stroke="([^"]+)"/)[1];
  h.evaluate("setMonitorDurationTask('pets')");
  const html = h.evaluate('monitorTaskDurationChart(monitor)');
  assert.match(html, /Median 0\.9s/);
  assert.doesNotMatch(html, /Median 1\.75s|','customers'/);
  assert.equal((html.match(/class="monitor-task-series"/g)||[]).length,1);
  assert.equal(html.match(/data-task="pets"><path[^>]+stroke="([^"]+)"/)[1], petColor);
  assert.doesNotMatch(html,/monitor-task-bar/);
  h.evaluate('renderMonitoring(monitor)');
  assert.equal(h.evaluate('state.monitorDurationTask'), 'pets');
  h.evaluate("setMonitorDurationTask('')");
  assert.equal(h.evaluate('state.monitorDurationTask'), '');
  assert.match(h.evaluate('monitorTaskDurationChart(monitor)'), /monitor-task-series/);
});

test('all-task history preserves missing-run gaps and never invents zeroes or queued timings', () => {
  const h = harness();
  h.context.attempts = [
    ['r1','customers',1000,'SUCCESS','01'],
    ['r1','pets',2000,'SUCCESS','01'],
    ['r2','customers',null,'FAILED','02'],
    ['r2','pets',2500,'SUCCESS','02'],
    ['r3','customers',3000,'SUCCESS','03'],
    ['r3','pets',0,'SKIPPED','03'],
  ].map(([run_id,task_id,duration_ms,status,hour])=>({dag_id:'wph_raw_to_stg',run_id,task_id,duration_ms,status,started_at:`2026-11-11T${hour}:00:00Z`}));
  const html = h.evaluate("allTaskDurationLines(attempts,['customers','pets'])");
  assert.equal((html.match(/class="monitor-task-point"/g)||[]).length,4);
  const customerPath = html.match(/data-task="customers"><path d="([^"]*)"/)[1];
  assert.equal((customerPath.match(/M/g)||[]).length,2);
  assert.doesNotMatch(customerPath,/L/);
  assert.match(html,/Overall median 2\.25s/);
  assert.match(html,/historical attempts: N\/A timing/);
  const skipped = h.evaluate("allTaskDurationLines(attempts,['customers','pets'],true)");
  assert.equal((skipped.match(/class="monitor-task-point"/g)||[]).length,5);
  assert.match(skipped,/Overall median 2\.25s/);
  assert.doesNotMatch(skipped,/NaN|Infinity/);
});

test('long task run history scrolls and never creates negative widths or invented queued values', () => {
  const h = harness();
  h.context.attempts = Array.from({length:50}, (_,n) => ({
    dag_id:'wph_raw_to_stg',run_id:`r-${String(n).padStart(2,'0')}`,task_id:'customers',
    started_at:`2026-11-${String(1+Math.floor(n/24)).padStart(2,'0')}T${String(n%24).padStart(2,'0')}:00:00Z`,
    duration_ms:1000+n*100,status:'SUCCESS',
  }));
  const html = h.evaluate('taskRunMedianBars(attempts)');
  assert.equal((html.match(/class="monitor-task-bar /g)||[]).length,50);
  assert.match(html,/monitor-chart-scroll/);
  assert.match(html,/Median 3\.45s/);
  assert.doesNotMatch(html,/width="-|NaN|queued segment/);
});

test('task inspector duration uses the same median as Monitoring', () => {
  const h = harness();
  h.context.monitor = taskDurationFixture();
  h.context.history = h.context.monitor.task_duration_history
    .filter((task) => task.task_id === 'customers')
    .map((task) => ({
      run: { dag_id: task.dag_id, run_id: task.run_id, started_at: task.run_started_at },
      task,
    }));
  const chart = h.evaluate('inspectorDurationChart(history)');
  assert.match(chart, /Median 1\.75s/);
  assert.equal((chart.match(/class="monitor-task-series"/g)||[]).length,1);
  assert.doesNotMatch(chart,/monitor-task-bar/);
  assert.doesNotMatch(chart, /Task target/);
});

test('DAG chart uses a true median for each DAG, never a shared 60-second target', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.history_runs = [
    ['raw-1','wph_raw_to_stg',1000],['raw-2','wph_raw_to_stg',2000],
    ['raw-outlier','wph_raw_to_stg',100000],['mart-1','wph_stg_to_sqlite',8000],
    ['mart-2','wph_stg_to_sqlite',10000],
  ].map(([run_id,dag_id,duration_ms])=>({run_id,dag_id,duration_ms,status:'SUCCESS',started_at:'2026-11-11T01:00:00Z'}));
  const {chart: html, labels} = h.evaluate('monitorDurationChart(monitor)');
  assert.match(labels,/RAW → STG Median 2s/);
  assert.match(labels,/STG → SQLite Median 9s/);
  assert.equal((html.match(/class="monitor-median-line"/g)||[]).length,2);
  assert.doesNotMatch(html,/monitor-target-line|Target 60|NaN/);
  h.context.monitor.history_runs.push(
    {dag_id:'wph_raw_to_stg',run_id:'running',duration_ms:999999,status:'RUNNING'},
    {dag_id:'wph_raw_to_stg',run_id:'missing',duration_ms:null,status:'FAILED'},
    {dag_id:'wph_raw_to_stg',run_id:'negative',duration_ms:-1,status:'SUCCESS'},
  );
  const {chart: filtered, labels: filteredLabels} = h.evaluate('monitorDurationChart(monitor)');
  assert.match(filteredLabels,/RAW → STG Median 2s/);
  assert.equal((filtered.match(/class="monitor-dag-point"/g)||[]).length,5);
});

test('DAG history has independent colored lines, real single points and exact log links', () => {
  const h = harness();
  h.context.monitor = monitoringFixture();
  h.context.monitor.history_runs = [
    {dag_id:'wph_raw_to_stg',run_id:'raw-new',duration_ms:3000,status:'SUCCESS',started_at:'2026-11-11T01:02:00Z'},
    {dag_id:'wph_stg_to_sqlite',run_id:'dwh-only',duration_ms:8000,status:'SUCCESS',started_at:'2026-11-11T01:01:00Z'},
    {dag_id:'wph_raw_to_stg',run_id:'raw-old',duration_ms:1000,status:'SUCCESS',started_at:'2026-11-11T01:00:00Z'},
  ];
  const html = h.evaluate('monitorDurationChart(monitor).chart');
  assert.equal((html.match(/class="monitor-dag-series"/g)||[]).length, 2);
  assert.equal((html.match(/class="monitor-dag-point"/g)||[]).length, 3);
  assert.match(html, /stroke="#168f84"/);
  assert.match(html, /stroke="#6489cc"/);
  assert.match(html, /openRun\('wph_stg_to_sqlite','dwh-only'\)/);
  const dwhSeries = html.match(/<g class="monitor-dag-series" data-dag="wph_stg_to_sqlite">([\s\S]*?)<\/g>/)[1];
  assert.match(dwhSeries, /<path d="M[^L"]+"/);
  assert.doesNotMatch(dwhSeries, /raw-old|raw-new/);
  assert.doesNotMatch(html, /<rect|Click a bar|NaN|undefined/);
  assert.match(html, /class="monitor-dag-baselines" pointer-events="none"/);
});

test('all duration median lines, labels and legends use red dashed styling', () => {
  const css=fs.readFileSync(path.join(__dirname,'../app/static/styles.css'),'utf8');
  assert.match(css,/\.monitor-median-line\s*\{[^}]*stroke: #cb4f4f;[^}]*stroke-dasharray: 6 5;/);
  assert.match(css,/\.monitor-duration-chart \.monitor-median-label\s*\{[^}]*fill: #cb4f4f;/);
  assert.match(css,/\.task-median-note\s*\{[^}]*color: #cb4f4f;/);
});

test('DAG run summary hides placeholders while active and preserves real zero results', () => {
  const h = harness();
  assert.equal(h.evaluate('runSummaryHtml(null)'), '');
  h.context.run = {
    status: 'RUNNING',
    source_rows: 0,
    loaded_rows: 0,
    rejected_rows: 0,
    duration_ms: null,
  };
  assert.equal(h.evaluate('runSummaryHtml(run)'), '');
  h.context.run.status = 'SUCCESS';
  h.context.run.duration_ms = 1500;
  const html = h.evaluate('runSummaryHtml(run)');
  assert.match(html, /Source rows/);
  assert.match(html, /Rejected rows<\/small><strong>0/);
  assert.match(html, /Duration/);
  assert.doesNotMatch(html, /<small>Status/);
  h.context.run.status = 'FAILED';
  const failed = h.evaluate('runSummaryHtml(run)');
  assert.match(failed, /Row counts were not confirmed/);
  assert.doesNotMatch(failed, /Source rows|Loaded rows|Rejected rows|class="metric"/);
});

test('header status sits beside run controls and refreshes even on Code tab', async () => {
  const h = harness();
  await h.evaluate('refreshCurrentPage()');
  await h.evaluate("openDag('wph_raw_to_stg')");
  const html = h.element('dagDetail').innerHTML;
  assert(html.indexOf('id="detailRunStatus"') < html.indexOf('id="detailDate"'));
  assert.match(h.element('detailBody').innerHTML, /Run in progress/);
  assert.doesNotMatch(h.element('detailBody').innerHTML, /<div class="metrics run-summary">/);
  h.evaluate("state.detailTab='code'");
  h.api.status = 'SUCCESS';
  await h.tick();
  assert.match(h.element('detailRunStatus').innerHTML, /SUCCESS/);
});
