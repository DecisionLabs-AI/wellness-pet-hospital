const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const source = fs.readFileSync(path.join(__dirname,'../app/static/sql-explorer.js'),'utf8');
function harness() {
  const elements = new Map(), calls=[];
  const element = id => {
    if(!elements.has(id)) elements.set(id,{innerHTML:'',textContent:'',value:'',hidden:false,disabled:false,addEventListener(){}});
    return elements.get(id);
  };
  element('sqlRowLimit').value='100';
  const fake={response:{},failure:null};
  const context=vm.createContext({
    console, URLSearchParams, document:{getElementById:element}, $:element,
    esc:value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    toast:message=>{element('toast').textContent=message;},
    api:async(url,options)=>{calls.push({url,options});if(fake.failure)throw new Error(fake.failure);return fake.handle ? fake.handle(url,options) : fake.response;},
  });
  vm.runInContext(source,context);
  return {element, calls, fake, context, run:code=>vm.runInContext(code,context)};
}
test('catalog exposes columns and preview submits only the selected table',async()=>{
  const h=harness();
  h.fake.response={tables:[{name:'fct_visits',kind:'Fact',row_count:42,columns:[{name:'visit_id',type:'INTEGER',nullable:false,primary_key:true}]}]};
  await h.run('loadSQLCatalog()');
  assert.match(h.element('sqlTableList').innerHTML,/fct_visits|42 rows/);
  assert.match(h.element('sqlColumns').innerHTML,/visit_id|PK|Preview 100 rows/);
  h.fake.response={columns:['visit_id'],rows:[[1]],returned_rows:1,elapsed_ms:1,truncated:false};
  await h.run('previewSQLTable()');
  const request=h.calls.at(-1);
  assert.equal(request.url,'/api/postgres/sql/query');
  assert.deepEqual(JSON.parse(request.options.body),{sql:'SELECT * FROM "fct_visits" LIMIT 100;',max_rows:100});
});
test('result values and aliases are escaped; NULL is visible',()=>{
  const h=harness();
  h.context.result={columns:['<script>x</script>','x'],rows:[['<img src=x onerror=alert(1)>',null]],returned_rows:1,elapsed_ms:2,truncated:true};
  h.run('renderSQLResult(result)');
  const html=h.element('sqlResults').innerHTML;
  assert.doesNotMatch(html,/<script>|<img/);
  assert.match(html,/&lt;img|&lt;script|NULL|Result capped/);
});
test('errors clear old results and re-enable the run button',async()=>{
  const h=harness();
  h.element('sqlEditor').value='SELECT bad FROM fct_visits';
  h.element('sqlResults').innerHTML='old results';
  h.fake.failure='SQL error: no such column: bad';
  await h.run('runSQLQuery()');
  assert.equal(h.element('sqlError').hidden,false);
  assert.match(h.element('sqlError').textContent,/no such column/);
  assert.doesNotMatch(h.element('sqlResults').innerHTML,/old results/);
  assert.equal(h.element('sqlRunButton').disabled,false);
});
test('examples do not auto-run and an empty query makes no request',async()=>{
  const h=harness();
  h.run("useSQLExample('sales')");
  assert.match(h.element('sqlEditor').value,/net_amount_cents|dim_branch/);
  assert.equal(h.calls.length,0);
  h.element('sqlEditor').value=' ';
  await h.run('runSQLQuery()');
  assert.equal(h.calls.length,0);
});

function sourceFixtures(h) {
  h.fake.handle=url=>{
    if(url.endsWith('/dates')) return {load_dates:['2026-09-01','2026-09-02'],backend:'google_drive'};
    if(url.includes('/catalog?')) return {tables:[
      {name:'branches',kind:'Entity',available:true,row_count:null,columns:[]},
      {name:'visits',kind:'Entity',available:false,row_count:null,columns:[]},
    ]};
    if(url.includes('/preview?')) return {zone:'raw',columns:['branch_id'],column_info:[{name:'branch_id',type:'CSV text',nullable:null}],rows:[['42']],returned_rows:1,total_rows:1,elapsed_ms:3,truncated:false};
    return {tables:[]};
  };
}
test('RAW selector loads actual dates, lists missing files, and hides the SQL editor',async()=>{
  const h=harness(); sourceFixtures(h);
  await h.run("setSQLSource('raw')");
  assert.equal(h.element('sqlSourceDate').value,'2026-09-02');
  assert.equal(h.element('sqlSourceDateLabel').hidden,false);
  assert.equal(h.element('sqlEditorPanel').hidden,true);
  assert.equal(h.element('sqlSourcePreviewPanel').hidden,false);
  assert.match(h.element('sqlTableList').innerHTML,/Source entities|Missing/);
  assert.match(h.element('sqlSourceStorage').textContent,/Google Drive/);
  assert(!h.calls.some(call=>call.url.includes('/preview')));
  await h.run("selectSQLTable('branches')");
  assert.match(h.element('sqlColumns').innerHTML,/CSV text|Source column/);
  assert.match(h.element('sqlResultMeta').textContent,/RAW · 2026-09-02 · branches/);
  assert(h.calls.every(call=>!call.options?.method || call.options.method==='GET'));
});
test('changing load date clears preview and a missing file never runs a query',async()=>{
  const h=harness(); sourceFixtures(h);
  await h.run("setSQLSource('raw');");
  await h.run("selectSQLTable('branches')");
  await h.run("setSQLSourceDate('2026-09-01')");
  assert.doesNotMatch(h.element('sqlResults').innerHTML,/>42</);
  assert.equal(h.run('sqlState.selected'),'');
  const count=h.calls.length;
  await h.run("selectSQLTable('visits')");
  assert.equal(h.calls.length,count);
  assert.match(h.element('sqlError').textContent,/Missing visits.csv/);
  await h.run("runSQLQuery()");
  assert.equal(h.calls.length,count);
});
test('late preview cannot overwrite a newly selected zone',async()=>{
  const h=harness(); sourceFixtures(h);
  await h.run("setSQLSource('raw')");
  const handle=h.fake.handle;
  let finish;
  h.fake.handle=url=>url.includes('/preview?') ? new Promise(resolve=>{finish=resolve;}) : handle(url);
  const old=h.run("selectSQLTable('branches')");
  await h.run("setSQLSource('dwh')");
  finish({zone:'raw',columns:['old'],column_info:[],rows:[['old-preview']],returned_rows:1,total_rows:1,elapsed_ms:1});
  await old;
  assert.doesNotMatch(h.element('sqlResults').innerHTML,/old-preview/);
  assert.equal(h.element('sqlEditorPanel').hidden,false);
  assert.equal(h.element('sqlSourceDateLabel').hidden,true);
});
test('PostgreSQL selection uses its own catalog and read-only query endpoint',async()=>{
  const h=harness();
  h.fake.response={tables:[{name:'dim_branch',kind:'Dimension',row_count:1,columns:[]}]};
  await h.run("setSQLSource('postgres')");
  assert.equal(h.calls.at(-1).url,'/api/postgres/sql/catalog');
  assert.equal(h.element('sqlEditorPanel').hidden,false);
  assert.equal(h.element('sqlSourceDateLabel').hidden,true);
  assert.match(h.element('sqlReadOnlyBadge').textContent,/PostgreSQL/);
  h.fake.response={columns:['branch_id'],rows:[[1]],returned_rows:1,elapsed_ms:1,truncated:false};
  await h.run("previewSQLTable()");
  assert.equal(h.calls.at(-1).url,'/api/postgres/sql/query');
});
