// Supabase analytical loader for the MVP pipeline.
// Secrets stay in Apps Script Properties and are never returned to the browser.

const SUPABASE_URL_KEY = 'WPH_SUPABASE_URL';
const SUPABASE_SERVICE_ROLE_KEY = 'WPH_SUPABASE_SERVICE_ROLE_KEY';

const SUPABASE_TASKS = [
  'dim_date',
  'dim_branch',
  'dim_customer',
  'dim_pet',
  'dim_employee',
  'dim_product',
  'dim_payment_method',
  'fct_visits',
  'fct_invoice_lines',
  'fct_payments',
];

const SUPABASE_CONFLICT_KEYS = {
  dim_date: 'date_key',
  dim_branch: 'branch_id',
  dim_customer: 'customer_id',
  dim_pet: 'pet_id',
  dim_employee: 'employee_id,effective_from',
  dim_product: 'product_id',
  dim_payment_method: 'payment_method_code',
  fct_visits: 'visit_id',
  fct_invoice_lines: 'invoice_item_id',
  fct_payments: 'invoice_id',
};

function saveSupabaseCredentials_(url, serviceRoleKey) {
  const properties = PropertiesService.getScriptProperties();
  const normalizedUrl = String(url || '').trim().replace(/\/+$/, '');
  const normalizedKey = String(serviceRoleKey || '').trim();
  if (normalizedUrl) properties.setProperty(SUPABASE_URL_KEY, normalizedUrl);
  if (normalizedKey) properties.setProperty(SUPABASE_SERVICE_ROLE_KEY, normalizedKey);
  return getSupabasePublicConfig_();
}

function getSupabasePublicConfig_() {
  const properties = PropertiesService.getScriptProperties();
  const url = properties.getProperty(SUPABASE_URL_KEY) || '';
  const hasServiceRoleKey = Boolean(properties.getProperty(SUPABASE_SERVICE_ROLE_KEY));
  return { url: url, configured: Boolean(url && hasServiceRoleKey), hasServiceRoleKey: hasServiceRoleKey };
}

function requireSupabaseConfig_() {
  const properties = PropertiesService.getScriptProperties();
  const url = properties.getProperty(SUPABASE_URL_KEY) || '';
  const serviceRoleKey = properties.getProperty(SUPABASE_SERVICE_ROLE_KEY) || '';
  if (!url || !serviceRoleKey) {
    throw new Error('ยังไม่ได้ตั้งค่า Supabase URL และ Service Role Key ในหน้า Configuration');
  }
  return { url: url.replace(/\/+$/, ''), serviceRoleKey: serviceRoleKey };
}

function testSupabaseAccess_(url, serviceRoleKey) {
  const stored = requireOrMergeSupabaseConfig_(url, serviceRoleKey);
  const response = UrlFetchApp.fetch(stored.url + '/rest/v1/dim_date?select=date_key&limit=1', {
    method: 'get',
    headers: supabaseHeaders_(stored.serviceRoleKey),
    muteHttpExceptions: true,
  });
  const code = response.getResponseCode();
  if (code < 200 || code >= 300) {
    throw new Error('Supabase access failed (' + code + '): ' + safeSupabaseError_(response));
  }
  return { url: stored.url, status: 'CONNECTED' };
}

function requireOrMergeSupabaseConfig_(url, serviceRoleKey) {
  const properties = PropertiesService.getScriptProperties();
  const mergedUrl = String(url || properties.getProperty(SUPABASE_URL_KEY) || '').trim().replace(/\/+$/, '');
  const mergedKey = String(serviceRoleKey || properties.getProperty(SUPABASE_SERVICE_ROLE_KEY) || '').trim();
  if (!mergedUrl || !mergedKey) throw new Error('กรุณาระบุ Supabase URL และ Service Role Key');
  return { url: mergedUrl, serviceRoleKey: mergedKey };
}

function loadSupabaseTask_(run, taskName) {
  if (SUPABASE_TASKS.indexOf(taskName) < 0) throw new Error('Unknown Supabase task: ' + taskName);
  requireSupabaseConfig_();
  const built = buildSupabaseRows_(taskName, run.loadDate);
  const loadedRows = supabaseUpsert_(taskName, built.rows, SUPABASE_CONFLICT_KEYS[taskName]);
  return {
    entity: taskName,
    status: 'SUCCESS',
    sourceRows: built.sourceRows,
    transformedRows: built.rows.length,
    loadedRows: loadedRows,
    rejectedRows: 0,
    message: 'Upsert เข้า Supabase สำเร็จ',
  };
}

function buildSupabaseRows_(taskName, loadDate) {
  if (taskName === 'dim_date') return buildDimDate_(loadDate);
  if (taskName === 'dim_branch') return buildDimBranch_(loadDate);
  if (taskName === 'dim_customer') return buildDimCustomer_(loadDate);
  if (taskName === 'dim_pet') return buildDimPet_(loadDate);
  if (taskName === 'dim_employee') return buildDimEmployee_(loadDate);
  if (taskName === 'dim_product') return buildDimProduct_(loadDate);
  if (taskName === 'dim_payment_method') return buildDimPaymentMethod_(loadDate);
  if (taskName === 'fct_visits') return buildFactVisits_(loadDate);
  if (taskName === 'fct_invoice_lines') return buildFactInvoiceLines_(loadDate);
  if (taskName === 'fct_payments') return buildFactPayments_(loadDate);
  throw new Error('No transformation registered for ' + taskName);
}

function buildDimDate_(loadDate) {
  const dates = {};
  function add(value) {
    const date = datePart_(value);
    if (date) dates[date] = true;
  }
  readStgRows_(loadDate, 'visits').forEach(function (row) { add(row.check_in_at); add(row.follow_up_date); });
  readStgRows_(loadDate, 'invoices').forEach(function (row) { add(row.invoice_date); });
  readStgRows_(loadDate, 'payments').forEach(function (row) { add(row.paid_at); });
  add(loadDate);
  const rows = Object.keys(dates).sort().map(function (dateText) {
    const date = new Date(dateText + 'T00:00:00Z');
    const day = date.getUTCDay();
    const month = date.getUTCMonth() + 1;
    return {
      date_key: Number(dateText.replace(/-/g, '')),
      full_date: dateText,
      day_name: ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'][day],
      day_of_week: day === 0 ? 7 : day,
      day_of_month: date.getUTCDate(),
      week_of_year: Number(Utilities.formatDate(date, 'UTC', 'w')),
      month_no: month,
      month_name: ['January','February','March','April','May','June','July','August','September','October','November','December'][month - 1],
      quarter_no: Math.floor((month - 1) / 3) + 1,
      year_no: date.getUTCFullYear(),
      is_weekend: day === 0 || day === 6,
      is_public_holiday: false,
      holiday_name: null,
    };
  });
  return { sourceRows: rows.length, rows: rows };
}

function buildDimBranch_(loadDate) {
  const source = readStgRows_(loadDate, 'branches');
  return { sourceRows: source.length, rows: source.map(function (row) {
    return {
      branch_id: numberOrNull_(row.branch_id),
      branch_name: row.name,
      phone: nullIfBlank_(row.phone),
      subdistrict: nullIfBlank_(row.subdistrict),
      district: nullIfBlank_(row.district),
      province: nullIfBlank_(row.province),
      postal_code: nullIfBlank_(row.postal_code),
      opened_date: datePart_(row.created_at),
      is_active: true,
    };
  }) };
}

function buildDimCustomer_(loadDate) {
  const source = readStgRows_(loadDate, 'customers');
  return { sourceRows: source.length, rows: source.map(function (row) {
    return {
      customer_id: numberOrNull_(row.customer_id),
      first_name: row.first_name,
      last_name: nullIfBlank_(row.last_name),
      phone: nullIfBlank_(row.phone),
      email: nullIfBlank_(row.email),
      subdistrict: nullIfBlank_(row.subdistrict),
      district: nullIfBlank_(row.district),
      province: nullIfBlank_(row.province),
      postal_code: nullIfBlank_(row.postal_code),
      registered_date: datePart_(row.created_at),
      is_active: true,
    };
  }) };
}

function buildDimPet_(loadDate) {
  const pets = readStgRows_(loadDate, 'pets');
  const species = indexBy_(readStgRows_(loadDate, 'species'), 'species_id');
  const breeds = indexBy_(readStgRows_(loadDate, 'breeds'), 'breed_id');
  const visits = readStgRows_(loadDate, 'visits');
  const visitDates = {};
  visits.forEach(function (visit) {
    const petId = String(visit.pet_id);
    const date = datePart_(visit.check_in_at);
    if (!date) return;
    if (!visitDates[petId]) visitDates[petId] = [];
    visitDates[petId].push(date);
  });
  return { sourceRows: pets.length, rows: pets.map(function (row) {
    const petVisits = (visitDates[String(row.pet_id)] || []).sort();
    const speciesRow = species[String(row.species_id)] || {};
    const breedRow = breeds[String(row.breed_id)] || {};
    return {
      pet_id: numberOrNull_(row.pet_id),
      pet_name: row.name,
      species_name: nullIfBlank_(speciesRow.name),
      breed_name: nullIfBlank_(breedRow.name),
      mixed_breed_detail: nullIfBlank_(row.mixed_breed_detail),
      sex: nullIfBlank_(row.sex),
      birth_date: datePart_(row.birth_date),
      age_range: ageRange_(row.birth_date, loadDate),
      color: nullIfBlank_(row.color),
      first_visit_date: petVisits.length ? petVisits[0] : null,
      last_visit_date: petVisits.length ? petVisits[petVisits.length - 1] : null,
    };
  }) };
}

function buildDimEmployee_(loadDate) {
  const source = readStgRows_(loadDate, 'employees');
  return { sourceRows: source.length, rows: source.map(function (row) {
    return {
      employee_id: numberOrNull_(row.employee_id),
      employee_code: row.employee_code,
      full_name: row.full_name,
      employee_role: String(row.role || '').toUpperCase(),
      license_no: nullIfBlank_(row.license_no),
      specialty: nullIfBlank_(row.specialty),
      home_branch_id: numberOrNull_(row.branch_id),
      is_active: booleanValue_(row.is_active),
      effective_from: datePart_(row.created_at) || loadDate,
      effective_to: null,
      is_current: true,
    };
  }) };
}

function buildDimProduct_(loadDate) {
  const source = readStgRows_(loadDate, 'products');
  return { sourceRows: source.length, rows: source.map(function (row) {
    return {
      product_id: numberOrNull_(row.product_id),
      product_type: String(row.product_type || '').toUpperCase(),
      sku: row.sku,
      product_name: row.name,
      generic_name: nullIfBlank_(row.generic_name),
      active_ingredient: nullIfBlank_(row.active_ingredient),
      strength: nullIfBlank_(row.strength),
      dosage_form: nullIfBlank_(row.dosage_form),
      pack_size: nullIfBlank_(row.pack_size),
      unit: nullIfBlank_(row.unit),
      standard_selling_price: numberOrZero_(row.selling_price),
      is_active: booleanValue_(row.is_active),
    };
  }) };
}

function buildDimPaymentMethod_(loadDate) {
  const source = readStgRows_(loadDate, 'payments');
  const methods = {};
  source.forEach(function (row) {
    const code = normalizePaymentMethod_(row.payment_method);
    methods[code] = {
      payment_method_code: code,
      payment_method_name: paymentMethodName_(code),
      channel_group: code === 'CASH' ? 'CASH' : 'DIGITAL',
      is_active: true,
    };
  });
  return { sourceRows: source.length, rows: Object.keys(methods).sort().map(function (key) { return methods[key]; }) };
}

function buildFactVisits_(loadDate) {
  const visits = readStgRows_(loadDate, 'visits');
  const pets = indexBy_(readStgRows_(loadDate, 'pets'), 'pet_id');
  const branchKeys = supabaseDimensionMap_('dim_branch', 'branch_id', 'branch_key');
  const customerKeys = supabaseDimensionMap_('dim_customer', 'customer_id', 'customer_key');
  const petKeys = supabaseDimensionMap_('dim_pet', 'pet_id', 'pet_key');
  const employeeKeys = supabaseDimensionMap_('dim_employee', 'employee_id', 'employee_key', 'is_current=eq.true');
  const loadedAt = nowIso_();
  return { sourceRows: visits.length, rows: visits.map(function (row) {
    const pet = pets[String(row.pet_id)] || {};
    const ownerCustomerId = pet.customer_id;
    return {
      visit_id: numberOrNull_(row.visit_id),
      visit_date_key: dateKey_(row.check_in_at),
      follow_up_date_key: dateKey_(row.follow_up_date),
      branch_key: requiredMapKey_(branchKeys, row.branch_id, 'branch_id'),
      owner_customer_key: requiredMapKey_(customerKeys, ownerCustomerId, 'owner customer_id'),
      brought_by_customer_key: requiredMapKey_(customerKeys, ownerCustomerId, 'brought-by customer_id'),
      pet_key: requiredMapKey_(petKeys, row.pet_id, 'pet_id'),
      doctor_employee_key: optionalMapKey_(employeeKeys, row.treating_doctor_id),
      nurse_employee_key: optionalMapKey_(employeeKeys, row.triage_nurse_id),
      brought_by_relationship: 'OWNER',
      visit_type: normalizeVisitType_(row.visit_type, row.appointment_id),
      visit_status: String(row.status || '').toUpperCase(),
      triage_level: nullIfBlank_(row.triage_level),
      check_in_at: nullIfBlank_(row.check_in_at),
      triaged_at: nullIfBlank_(row.triaged_at),
      doctor_started_at: nullIfBlank_(row.doctor_started_at),
      completed_at: nullIfBlank_(row.completed_at),
      visit_count: 1,
      wait_triage_minutes: minutesBetween_(row.check_in_at, row.triaged_at),
      wait_doctor_minutes: minutesBetween_(row.triaged_at, row.doctor_started_at),
      treatment_minutes: minutesBetween_(row.doctor_started_at, row.completed_at),
      total_visit_minutes: minutesBetween_(row.check_in_at, row.completed_at),
      temperature_c: numberOrNull_(row.temperature_c),
      weight_kg: numberOrNull_(row.weight_kg),
      heart_rate_bpm: numberOrNull_(row.heart_rate_bpm),
      respiratory_rate_bpm: numberOrNull_(row.respiratory_rate_bpm),
      loaded_at: loadedAt,
    };
  }) };
}

function buildFactInvoiceLines_(loadDate) {
  const items = readStgRows_(loadDate, 'invoice_items');
  const invoices = indexBy_(readStgRows_(loadDate, 'invoices'), 'invoice_id');
  const branchKeys = supabaseDimensionMap_('dim_branch', 'branch_id', 'branch_key');
  const customerKeys = supabaseDimensionMap_('dim_customer', 'customer_id', 'customer_key');
  const petKeys = supabaseDimensionMap_('dim_pet', 'pet_id', 'pet_key');
  const productKeys = supabaseDimensionMap_('dim_product', 'product_id', 'product_key');
  const loadedAt = nowIso_();
  return { sourceRows: items.length, rows: items.map(function (row) {
    const invoice = invoices[String(row.invoice_id)];
    if (!invoice) throw new Error('invoice_id ' + row.invoice_id + ' ไม่มีใน invoices');
    const quantity = numberOrZero_(row.quantity);
    const unitPrice = numberOrZero_(row.unit_price);
    const unitCost = numberOrZero_(row.unit_cost);
    const discount = numberOrZero_(row.discount_amount);
    const gross = quantity * unitPrice;
    const net = row.total_amount === '' ? gross - discount : numberOrZero_(row.total_amount);
    const cost = quantity * unitCost;
    return {
      invoice_item_id: numberOrNull_(row.invoice_item_id),
      invoice_id: numberOrNull_(row.invoice_id),
      visit_id: numberOrNull_(invoice.visit_id),
      invoice_date_key: dateKey_(invoice.invoice_date),
      branch_key: requiredMapKey_(branchKeys, invoice.branch_id, 'branch_id'),
      bill_to_customer_key: requiredMapKey_(customerKeys, invoice.customer_id, 'bill-to customer_id'),
      pet_key: optionalMapKey_(petKeys, invoice.pet_id),
      product_key: optionalMapKey_(productKeys, row.product_id),
      quantity: quantity,
      unit_price: unitPrice,
      gross_amount: roundMoney_(gross),
      discount_amount: discount,
      net_amount: roundMoney_(net),
      unit_cost: unitCost,
      cost_amount: roundMoney_(cost),
      margin_amount: roundMoney_(net - cost),
      line_count: 1,
      loaded_at: loadedAt,
    };
  }) };
}

function buildFactPayments_(loadDate) {
  const payments = readStgRows_(loadDate, 'payments');
  const invoices = indexBy_(readStgRows_(loadDate, 'invoices'), 'invoice_id');
  const branchKeys = supabaseDimensionMap_('dim_branch', 'branch_id', 'branch_key');
  const customerKeys = supabaseDimensionMap_('dim_customer', 'customer_id', 'customer_key');
  const paymentMethodKeys = supabaseDimensionMap_('dim_payment_method', 'payment_method_code', 'payment_method_key');
  const loadedAt = nowIso_();
  return { sourceRows: payments.length, rows: payments.map(function (row) {
    const invoice = invoices[String(row.invoice_id)];
    if (!invoice) throw new Error('invoice_id ' + row.invoice_id + ' ไม่มีใน invoices');
    const methodCode = normalizePaymentMethod_(row.payment_method);
    const customerKey = requiredMapKey_(customerKeys, invoice.customer_id, 'bill-to customer_id');
    return {
      invoice_id: numberOrNull_(row.invoice_id),
      payment_date_key: dateKey_(row.paid_at),
      branch_key: requiredMapKey_(branchKeys, invoice.branch_id, 'branch_id'),
      bill_to_customer_key: customerKey,
      payer_customer_key: customerKey,
      payment_method_key: requiredMapKey_(paymentMethodKeys, methodCode, 'payment_method_code'),
      payment_status: String(row.status || '').toUpperCase(),
      paid_amount: numberOrZero_(row.amount),
      payment_count: 1,
      loaded_at: loadedAt,
    };
  }) };
}

function readStgRows_(loadDate, entity) {
  const config = requirePipelineConfig_();
  const root = DriveApp.getFolderById(config.stgFolderId);
  const partition = findFolder_(root, 'load_date=' + loadDate);
  if (!partition) throw new Error('ไม่พบ STG partition สำหรับวันที่ ' + loadDate);
  if (!findFile_(partition, '_SUCCESS')) throw new Error('STG partition ยังไม่มี _SUCCESS');
  const file = findFile_(partition, entity + '.csv');
  if (!file) throw new Error('ไม่พบ STG file: ' + entity + '.csv');
  const parsed = Utilities.parseCsv(file.getBlob().getDataAsString('UTF-8'));
  if (!parsed.length) return [];
  const headers = parsed[0].map(function (value) { return String(value).trim(); });
  return parsed.slice(1).filter(function (row) { return row.some(function (value) { return String(value || '').trim() !== ''; }); }).map(function (row) {
    const object = {};
    headers.forEach(function (header, index) { object[header] = row[index] == null ? '' : String(row[index]).trim(); });
    return object;
  });
}

function supabaseUpsert_(table, rows, conflictKeys) {
  if (!rows.length) return 0;
  const config = requireSupabaseConfig_();
  let loaded = 0;
  const batchSize = 200;
  for (let start = 0; start < rows.length; start += batchSize) {
    const chunk = rows.slice(start, start + batchSize);
    const url = config.url + '/rest/v1/' + encodeURIComponent(table) + '?on_conflict=' + encodeURIComponent(conflictKeys);
    const headers = supabaseHeaders_(config.serviceRoleKey);
    headers.Prefer = 'resolution=merge-duplicates,return=representation';
    const response = UrlFetchApp.fetch(url, {
      method: 'post',
      contentType: 'application/json',
      headers: headers,
      payload: JSON.stringify(chunk),
      muteHttpExceptions: true,
    });
    const code = response.getResponseCode();
    if (code < 200 || code >= 300) {
      throw new Error('Supabase upsert ' + table + ' failed (' + code + '): ' + safeSupabaseError_(response));
    }
    const body = response.getContentText();
    loaded += body ? JSON.parse(body).length : chunk.length;
  }
  return loaded;
}

function supabaseDimensionMap_(table, businessColumn, keyColumn, filter) {
  const config = requireSupabaseConfig_();
  const query = ['select=' + encodeURIComponent(businessColumn + ',' + keyColumn)];
  if (filter) query.push(filter);
  const response = UrlFetchApp.fetch(config.url + '/rest/v1/' + encodeURIComponent(table) + '?' + query.join('&'), {
    method: 'get',
    headers: supabaseHeaders_(config.serviceRoleKey),
    muteHttpExceptions: true,
  });
  const code = response.getResponseCode();
  if (code < 200 || code >= 300) {
    throw new Error('Supabase select ' + table + ' failed (' + code + '): ' + safeSupabaseError_(response));
  }
  const map = {};
  JSON.parse(response.getContentText() || '[]').forEach(function (row) { map[String(row[businessColumn])] = row[keyColumn]; });
  return map;
}

function writeSupabaseRunAudit_(run) {
  try {
    supabaseUpsert_('wph_pipeline_runs', [{
      run_id: run.runId,
      dag_id: run.dagId,
      load_date: run.loadDate,
      status: run.status,
      source_rows: Number((run.summary || {}).sourceRows || 0),
      loaded_rows: Number((run.summary || {}).loadedRows || 0),
      rejected_rows: Number((run.summary || {}).rejectedRows || 0),
      started_at: run.startedAt,
      finished_at: run.finishedAt,
      duration_ms: Number(run.durationMs || 0),
      details: {
        loadMode: run.loadMode || 'INCREMENTAL',
        preflight: run.preflight || {},
        summary: run.summary || {},
        sla: run.sla || {},
        notification: run.notification || {},
        tasks: run.entities || {},
      },
    }], 'run_id');
  } catch (error) {
    run.auditWarning = error.message || String(error);
  }
}

function supabaseHeaders_(serviceRoleKey) {
  const headers = { apikey: serviceRoleKey, Accept: 'application/json' };
  // New sb_secret_* keys authenticate through apikey only. Legacy service_role JWTs
  // continue to require the Authorization header during the migration period.
  if (String(serviceRoleKey || '').indexOf('sb_secret_') !== 0) {
    headers.Authorization = 'Bearer ' + serviceRoleKey;
  }
  return headers;
}

function safeSupabaseError_(response) {
  const text = String(response.getContentText() || '').slice(0, 800);
  return text.replace(/[\r\n]+/g, ' ');
}

function indexBy_(rows, field) {
  const map = {};
  rows.forEach(function (row) { map[String(row[field])] = row; });
  return map;
}

function requiredMapKey_(map, value, label) {
  const key = map[String(value)];
  if (key == null) throw new Error('ไม่พบ Dimension key สำหรับ ' + label + '=' + value);
  return key;
}

function optionalMapKey_(map, value) {
  if (value == null || String(value).trim() === '') return null;
  return map[String(value)] == null ? null : map[String(value)];
}

function nullIfBlank_(value) { return value == null || String(value).trim() === '' ? null : String(value).trim(); }
function numberOrNull_(value) { return value == null || String(value).trim() === '' ? null : Number(value); }
function numberOrZero_(value) { const number = Number(value); return Number.isFinite(number) ? number : 0; }
function booleanValue_(value) { return /^(true|1|yes|y)$/i.test(String(value || '').trim()); }
function roundMoney_(value) { return Math.round(Number(value || 0) * 100) / 100; }

function datePart_(value) {
  if (!value) return null;
  const text = String(value).trim();
  const direct = text.match(/^\d{4}-\d{2}-\d{2}/);
  if (direct) return direct[0];
  const date = new Date(text);
  return isNaN(date.getTime()) ? null : Utilities.formatDate(date, 'Asia/Bangkok', 'yyyy-MM-dd');
}

function dateKey_(value) {
  const date = datePart_(value);
  return date ? Number(date.replace(/-/g, '')) : null;
}

function minutesBetween_(start, end) {
  if (!start || !end) return null;
  const startDate = new Date(start);
  const endDate = new Date(end);
  if (isNaN(startDate.getTime()) || isNaN(endDate.getTime())) return null;
  return Math.max(0, Math.round((endDate.getTime() - startDate.getTime()) / 60000));
}

function ageRange_(birthDate, asOfDate) {
  const birth = datePart_(birthDate);
  const asOf = datePart_(asOfDate);
  if (!birth || !asOf) return null;
  const years = (new Date(asOf + 'T00:00:00Z') - new Date(birth + 'T00:00:00Z')) / 31557600000;
  if (years < 2) return '0-1_YEAR';
  if (years < 7) return '2-6_YEARS';
  return '7_PLUS_YEARS';
}

function normalizePaymentMethod_(value) {
  const text = String(value || 'OTHER').trim().toUpperCase().replace(/[\s-]+/g, '_');
  if (text === 'CREDIT_CARD' || text === 'DEBIT_CARD') return 'CARD';
  if (text === 'BANK_TRANSFER') return 'TRANSFER';
  if (text === 'PROMPTPAY') return 'QR';
  return text || 'OTHER';
}

function paymentMethodName_(code) {
  const names = { CASH: 'Cash', CARD: 'Card', TRANSFER: 'Bank transfer', QR: 'QR payment', OTHER: 'Other' };
  return names[code] || code.replace(/_/g, ' ');
}

function normalizeVisitType_(value, appointmentId) {
  const type = String(value || '').trim().toUpperCase().replace(/[\s-]+/g, '_');
  if (type === 'APPOINTMENT' || type === 'BOOKING') return 'BOOKING';
  if (type === 'WALKIN' || type === 'WALK_IN') return 'WALK_IN';
  return appointmentId ? 'BOOKING' : 'WALK_IN';
}
