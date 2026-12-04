// Read-only warehouse explorer. Never invokes a DAG or saves a query/result.
const sqlState = { tables: [], selected: '', running: false, catalogRequest: 0,
  zone: 'postgres', loadDate: '', dates: [], backend: '', context: 0, previewRequest: 0 };
function isSQLWarehouse() { return ['dwh', 'postgres'].includes(sqlState.zone); }
function sqlEndpoint(action) { return (sqlState.zone === 'postgres' ? '/api/postgres/sql/' : '/api/sql/') + action; }
const SQL_EXAMPLES = {
  visits: `SELECT d.full_date, COUNT(*) AS visits
FROM fct_visits AS v
JOIN dim_date AS d ON d.date_key = v.visit_date_key
GROUP BY d.full_date
ORDER BY d.full_date;`,
  sales: `-- Aggregate integer cents before converting to currency units.
SELECT b.branch_name,
       ROUND(SUM(f.net_amount_cents) / 100.0, 2) AS net_sales
FROM fct_invoice_lines AS f
JOIN dim_branch AS b ON b.branch_id = f.branch_key
GROUP BY b.branch_id, b.branch_name
ORDER BY net_sales DESC;`,
  counts: `SELECT 'fct_visits' AS table_name, COUNT(*) AS row_count FROM fct_visits
UNION ALL
SELECT 'fct_invoice_lines', COUNT(*) FROM fct_invoice_lines
UNION ALL
SELECT 'fct_payments', COUNT(*) FROM fct_payments;`,
};

function updateSQLSourceUI() {
  const dwh = isSQLWarehouse();
  $('sqlEditorPanel').hidden = !dwh;
  $('sqlSourcePreviewPanel').hidden = dwh;
  $('sqlSourceDateLabel').hidden = dwh;
  $('sqlReadOnlyBadge').textContent = `● Read-only · ${sqlState.zone === 'postgres' ? 'PostgreSQL' : dwh ? 'warehouse.db' : sqlState.zone.toUpperCase() + ' CSV'}`;
  $('sqlNotice').textContent = dwh
    ? 'SELECT / WITH queries only · Up to 500 rows · 3-second execution limit · Read-only warehouse access'
    : 'CSV preview only · First 100 rows · Files up to 10 MB · No SQL or data changes';
  $('sqlSourceStorage').textContent = dwh ? 'Current cumulative warehouse'
    : `${sqlState.backend === 'google_drive' ? 'Google Drive' : sqlState.backend === 'local' ? 'Local CSV storage' : 'Connecting…'}${sqlState.loadDate ? ' · ' + sqlState.loadDate : ''}`;
}
function clearSQLResults() {
  $('sqlError').hidden = true;
  $('sqlError').textContent = '';
  $('sqlResultMeta').textContent = 'No results for this selection yet';
  $('sqlResults').innerHTML = '<div class="sql-empty">Select a table to preview, or run a DWH query.</div>';
  $('sqlSourceContext').textContent = 'Select an entity to preview its first 100 rows.';
}
function setSQLSource(zone) {
  if (!['raw','stg','dwh','postgres'].includes(zone)) return;
  sqlState.zone = zone;
  sqlState.context++;
  sqlState.tables = [];
  sqlState.selected = '';
  sqlState.loadDate = '';
  sqlState.backend = '';
  sqlState.dates = [];
  sqlState.running = false;
  $('sqlRunButton').disabled = false;
  $('sqlRunButton').textContent = '▶ Run query';
  clearSQLResults();
  updateSQLSourceUI();
  return loadSQLCatalog();
}
function setSQLSourceDate(value) {
  if (!sqlState.dates.includes(value)) return;
  sqlState.loadDate = value;
  sqlState.selected = '';
  sqlState.context++;
  clearSQLResults();
  return loadSQLCatalog(false);
}
function refreshSQLSource() {
  sqlState.context++;
  sqlState.running = false;
  $('sqlRunButton').disabled = false;
  $('sqlRunButton').textContent = '▶ Run query';
  clearSQLResults();
  return loadSQLCatalog();
}
async function loadSQLCatalog(refreshDates = true) {
  const request = ++sqlState.catalogRequest;
  const zone = sqlState.zone;
  $('sqlTableList').innerHTML = '<div class="sql-empty">Loading tables…</div>';
  $('sqlColumns').innerHTML = '';
  try {
    let data;
    if (isSQLWarehouse()) {
      data = await api(sqlEndpoint('catalog'));
    } else {
      if (refreshDates) {
        const source = await api(`/api/sql/sources/${zone}/dates`);
        if (request !== sqlState.catalogRequest) return;
        sqlState.dates = source.load_dates;
        sqlState.backend = source.backend;
        if (!sqlState.dates.includes(sqlState.loadDate)) sqlState.loadDate = sqlState.dates.at(-1) || '';
      }
      $('sqlSourceDate').innerHTML = sqlState.dates.length ? sqlState.dates.map(day => `<option value="${esc(day)}">${esc(day)}</option>`).join('') : '<option value="">No load dates found</option>';
      $('sqlSourceDate').value = sqlState.loadDate;
      $('sqlSourceDate').disabled = !sqlState.dates.length;
      updateSQLSourceUI();
      if (!sqlState.loadDate) {
        sqlState.tables = [];
        renderSQLCatalog();
        return;
      }
      data = await api(`/api/sql/sources/${zone}/catalog?${new URLSearchParams({load_date:sqlState.loadDate})}`);
    }
    if (request !== sqlState.catalogRequest || sqlState.zone !== zone) return;
    sqlState.tables = data.tables;
    if (!isSQLWarehouse()) sqlState.selected = '';
    else if (!data.tables.some(table => table.name === sqlState.selected))
      sqlState.selected = data.tables[0]?.name || '';
    updateSQLSourceUI();
    renderSQLCatalog();
  } catch (error) {
    if (request !== sqlState.catalogRequest) return;
    sqlState.tables = [];
    sqlState.selected = '';
    $('sqlTableList').innerHTML = `<div class="sql-catalog-error">${esc(error.message)}</div>`;
    $('sqlColumns').innerHTML = '';
    if (!isSQLWarehouse()) {
      sqlState.backend = '';
      $('sqlSourceStorage').textContent = 'Source could not be read';
    }
  }
}
function renderSQLCatalog() {
  const dwh = isSQLWarehouse();
  $('sqlTableList').innerHTML = sqlState.tables.length ? (dwh ? ['Dimension', 'Fact'] : ['Entity']).map(kind =>
    `<div class="sql-kind">${kind === 'Dimension' ? 'Dimensions' : kind === 'Fact' ? 'Facts' : 'Source entities · ' + sqlState.tables.filter(table=>table.available).length + '/' + sqlState.tables.length + ' files'}</div>` +
    sqlState.tables.filter(table => table.kind === kind).map(table =>
      `<button class="sql-table ${table.name === sqlState.selected ? 'selected' : ''}" data-table="${esc(table.name)}" onclick="selectSQLTable(this.dataset.table)" aria-pressed="${table.name === sqlState.selected}"><span>${esc(table.name)}</span><small class="${table.available === false ? 'sql-missing' : ''}">${table.row_count == null ? (table.available ? 'CSV' : 'Missing') : table.row_count.toLocaleString('en-US') + ' rows'}</small></button>`
    ).join('')
  ).join('') : `<div class="sql-empty">${dwh ? 'No Dim / Fact tables found. Run STG → DWH first.' : 'No CSV partitions found in this source.'}</div>`;
  const table = sqlState.tables.find(item => item.name === sqlState.selected);
  $('sqlColumns').innerHTML = table ? `<div class="sql-columns-heading"><b>${esc(table.name)}</b><button class="action" onclick="previewSQLTable()" ${table.available === false ? 'disabled' : ''}>Preview 100 rows →</button></div>${table.columns.length ? `<div class="sql-column-list"><table><thead><tr><th>Column</th><th>Type</th></tr></thead><tbody>${table.columns.map(column => `<tr><td>${esc(column.name)}${column.primary_key ? '<span class="sql-pk">PK</span>' : ''}<small>${!dwh ? 'Source column' : column.nullable ? 'Nullable' : 'Required'}</small></td><td>${esc(column.type)}</td></tr>`).join('')}</tbody></table></div>` : ''}` : '';
}
function selectSQLTable(name) {
  if (!sqlState.tables.some(table => table.name === name)) return;
  sqlState.selected = name;
  renderSQLCatalog();
  if (!isSQLWarehouse()) return previewSQLTable();
}
function previewSQLTable() {
  if (!isSQLWarehouse()) return previewSQLSource();
  if (sqlState.running) return;
  const table = sqlState.tables.find(item => item.name === sqlState.selected);
  if (!table) return;
  $('sqlEditor').value = `SELECT * FROM "${table.name.replace(/"/g, '""')}" LIMIT 100;`;
  $('sqlExample').value = '';
  $('sqlRowLimit').value = '100';
  return runSQLQuery();
}
async function previewSQLSource() {
  const table = sqlState.tables.find(item => item.name === sqlState.selected);
  if (!table) return;
  const zone = sqlState.zone, day = sqlState.loadDate, entity = table.name;
  const context = sqlState.context, request = ++sqlState.previewRequest;
  const current = () => context === sqlState.context && request === sqlState.previewRequest && entity === sqlState.selected;
  clearSQLResults();
  $('sqlSourceContext').textContent = `${zone.toUpperCase()}/load_date=${day}/${entity}.csv`;
  if (!table.available) {
    $('sqlError').textContent = `Missing ${entity}.csv in ${zone.toUpperCase()} for ${day}. No source file was created or loaded.`;
    $('sqlError').hidden = false;
    return;
  }
  $('sqlResultMeta').textContent = `Reading ${zone.toUpperCase()} CSV…`;
  try {
    const data = await api(`/api/sql/sources/${zone}/preview?${new URLSearchParams({load_date:day,entity})}`);
    if (!current()) return;
    table.columns = data.column_info;
    table.row_count = data.total_rows;
    renderSQLCatalog();
    renderSQLResult(data);
    $('sqlResultMeta').textContent = `${zone.toUpperCase()} · ${day} · ${entity} · ${data.returned_rows} / ${data.total_rows} rows · ${data.elapsed_ms} ms`;
  } catch (error) {
    if (!current()) return;
    $('sqlError').textContent = error.message;
    $('sqlError').hidden = false;
    $('sqlResultMeta').textContent = 'Preview not completed';
  }
}
function useSQLExample(name) {
  if (SQL_EXAMPLES[name]) $('sqlEditor').value = SQL_EXAMPLES[name];
}
function renderSQLResult(data) {
  $('sqlResultMeta').textContent = `${data.returned_rows.toLocaleString('en-US')} rows returned · ${data.elapsed_ms} ms${data.truncated ? ' · Result capped' : ''}`;
  const notice = data.truncated || data.cells_truncated
    ? `<div class="sql-result-notice">${data.truncated ? (data.zone ? 'CSV preview is limited to the first 100 rows and the response-size limit. ' : 'Result capped by the row or response-size limit. Add filters to narrow your query. ') : ''}${data.cells_truncated ? 'Long cell values were shortened for display.' : ''}</div>` : '';
  const body = data.rows.length ? data.rows.map(row => `<tr>${row.map(cell => `<td>${cell === null ? '<span class="sql-null">NULL</span>' : esc(cell)}</td>`).join('')}</tr>`).join('') : `<tr><td colspan="${Math.max(1,data.columns.length)}" class="empty">${data.zone ? 'CSV has a header but no data rows.' : 'Query succeeded — no matching rows.'}</td></tr>`;
  $('sqlResults').innerHTML = `${notice}<div class="sql-result-scroll"><table><thead><tr>${data.columns.map(name => `<th>${esc(name)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
}
async function runSQLQuery() {
  if (!isSQLWarehouse()) return toast('SQL is available for DWH only. RAW / STG use CSV Preview.', true);
  if (sqlState.running) return;
  const context = sqlState.context;
  const sql = $('sqlEditor').value.trim();
  if (!sql) return toast('Enter a SELECT query first.', true);
  sqlState.running = true;
  $('sqlRunButton').disabled = true;
  $('sqlRunButton').textContent = 'Running…';
  $('sqlError').hidden = true;
  $('sqlError').textContent = '';
  $('sqlResultMeta').textContent = 'Running read-only query…';
  $('sqlResults').innerHTML = '<div class="sql-empty">Reading warehouse.db…</div>';
  try {
    const data = await api(sqlEndpoint('query'), {method:'POST', body:JSON.stringify({sql, max_rows:Number($('sqlRowLimit').value)})});
    if (context !== sqlState.context) return;
    renderSQLResult(data);
  } catch (error) {
    if (context !== sqlState.context) return;
    $('sqlError').textContent = error.message;
    $('sqlError').hidden = false;
    $('sqlResultMeta').textContent = 'Query not completed';
    $('sqlResults').innerHTML = '<div class="sql-empty">No results shown. Correct the query and try again.</div>';
  } finally {
    if (context === sqlState.context) {
      sqlState.running = false;
      $('sqlRunButton').disabled = false;
      $('sqlRunButton').textContent = '▶ Run query';
    }
  }
}
document.getElementById('sqlEditor')?.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault();
    runSQLQuery();
  }
});
