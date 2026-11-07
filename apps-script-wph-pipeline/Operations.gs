// Operational controls shared by all pipeline DAGs.

const OPS_SETTINGS_KEY = 'WPH_OPERATIONAL_SETTINGS';

function getOperationalSettings() {
  return getOperationalSettings_();
}

function getOperationalSettings_() {
  const defaults = {
    expectedArrivalTime: '08:00',
    maxDurationMinutes: 15,
    maxRetries: 2,
    alertEmail: '',
  };
  const stored = PropertiesService.getScriptProperties().getProperty(OPS_SETTINGS_KEY);
  if (!stored) return defaults;
  try {
    return Object.assign(defaults, JSON.parse(stored));
  } catch (ignore) {
    return defaults;
  }
}

function saveOperationalSettings_(input) {
  const settings = getOperationalSettings_();
  const next = input || {};
  if (/^\d{2}:\d{2}$/.test(String(next.expectedArrivalTime || ''))) {
    settings.expectedArrivalTime = next.expectedArrivalTime;
  }
  const duration = Number(next.maxDurationMinutes);
  if (Number.isFinite(duration) && duration > 0) settings.maxDurationMinutes = Math.min(360, duration);
  const retries = Number(next.maxRetries);
  if (Number.isFinite(retries) && retries >= 0) settings.maxRetries = Math.min(5, Math.floor(retries));
  settings.alertEmail = String(next.alertEmail || '').trim();
  PropertiesService.getScriptProperties().setProperty(OPS_SETTINGS_KEY, JSON.stringify(settings));
  return settings;
}

function preflightDag_(dagId, loadDate, options) {
  const config = requirePipelineConfig_();
  const expectedEntities = Object.keys(WPH_SCHEMAS);
  const result = {
    status: 'PASSED',
    checkedAt: nowIso_(),
    expectedFiles: dagId === RAW_DAG_ID ? 0 : expectedEntities.length,
    receivedFiles: 0,
    missingFiles: [],
    emptyFiles: [],
    successMarkerFound: false,
    latestSourceModifiedAt: null,
    message: 'Preflight passed',
  };

  if (options && options.testScenario === 'MISSING_FILE') {
    result.status = 'WAITING_SOURCE';
    result.missingFiles = ['payments.csv (simulated)'];
    result.message = 'Simulated missing source file: payments.csv';
    return result;
  }
  if (dagId === RAW_DAG_ID) return result;

  const rootId = dagId === STG_DAG_ID ? config.rawFolderId : config.stgFolderId;
  const zoneName = dagId === STG_DAG_ID ? 'RAW' : 'STG';
  const root = DriveApp.getFolderById(rootId);
  const partition = findFolder_(root, 'load_date=' + loadDate);
  if (!partition) {
    result.status = 'WAITING_SOURCE';
    result.missingFiles = expectedEntities.map(function (entity) { return entity + '.csv'; });
    result.message = 'ไม่พบ ' + zoneName + ' partition สำหรับวันที่ ' + loadDate;
    return result;
  }

  const successMarker = findFile_(partition, '_SUCCESS');
  result.successMarkerFound = Boolean(successMarker);
  let latestModifiedAt = successMarker ? successMarker.getLastUpdated() : null;
  expectedEntities.forEach(function (entity) {
    const fileName = entity + '.csv';
    const file = findFile_(partition, fileName);
    if (!file) result.missingFiles.push(fileName);
    else {
      result.receivedFiles += 1;
      if (file.getSize() === 0) result.emptyFiles.push(fileName);
      const fileModifiedAt = file.getLastUpdated();
      if (!latestModifiedAt || fileModifiedAt.getTime() > latestModifiedAt.getTime()) latestModifiedAt = fileModifiedAt;
    }
  });
  result.latestSourceModifiedAt = latestModifiedAt ? latestModifiedAt.toISOString() : null;

  if (!result.successMarkerFound || result.missingFiles.length || result.emptyFiles.length) {
    result.status = result.missingFiles.length ? 'WAITING_SOURCE' : 'FAILED';
    result.message = [
      !result.successMarkerFound ? '_SUCCESS missing' : '',
      result.missingFiles.length ? 'Missing: ' + result.missingFiles.join(', ') : '',
      result.emptyFiles.length ? 'Empty: ' + result.emptyFiles.join(', ') : '',
    ].filter(Boolean).join(' | ');
  }
  return result;
}

function applyTaskQualityMetrics_(result, options, entity) {
  const expectedLoaded = result.transformedRows != null
    ? Number(result.transformedRows || 0)
    : Math.max(0, Number(result.sourceRows || 0) - Number(result.rejectedRows || 0));
  if (options && options.testScenario === 'RECONCILIATION' && entity === 'payments') {
    result.loadedRows = Math.max(0, Number(result.loadedRows || 0) - 1);
    result.message = 'Simulated target count mismatch';
  }
  result.expectedLoadedRows = expectedLoaded;
  result.recordDifference = Number(result.loadedRows || 0) - expectedLoaded;
  result.reconciliationStatus = result.recordDifference === 0 ? 'PASSED' : 'FAILED';
  if (result.reconciliationStatus === 'FAILED') result.status = 'FAILED';
  const seconds = Math.max(0.001, Number(result.durationMs || 0) / 1000);
  result.throughputRowsPerSecond = Math.round(Number(result.loadedRows || 0) / seconds * 10) / 10;
  return result;
}

function isRetryablePipelineError_(error) {
  const message = String(error && error.message ? error.message : error);
  return /\((429|500|502|503|504)\)|timeout|temporar|service unavailable/i.test(message);
}

function evaluateRunSla_(run) {
  const settings = getOperationalSettings_();
  const today = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  const yesterday = Utilities.formatDate(new Date(Date.now() - 86400000), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  const durationMinutes = Number(run.durationMs || 0) / 60000;
  if (run.loadDate !== yesterday) {
    return { status: 'NOT_EVALUATED', reason: 'Historical or non-T-1 run', durationMinutes: durationMinutes };
  }
  const deadline = new Date(today + 'T' + settings.expectedArrivalTime + ':00+07:00');
  const sourceReadyAt = run.preflight && run.preflight.latestSourceModifiedAt
    ? new Date(run.preflight.latestSourceModifiedAt)
    : new Date(run.startedAt);
  const lateMinutes = Math.max(0, Math.round((sourceReadyAt.getTime() - deadline.getTime()) / 60000));
  const durationBreach = durationMinutes > Number(settings.maxDurationMinutes);
  return {
    status: lateMinutes > 0 || durationBreach ? 'BREACHED' : 'PASSED',
    expectedArrivalTime: settings.expectedArrivalTime,
    maxDurationMinutes: Number(settings.maxDurationMinutes),
    durationMinutes: Math.round(durationMinutes * 100) / 100,
    sourceReadyAt: sourceReadyAt.toISOString(),
    lateMinutes: lateMinutes,
  };
}

function sendRunNotification_(run) {
  const settings = getOperationalSettings_();
  if (!settings.alertEmail) return { status: 'DISABLED' };
  const sla = run.sla || {};
  const subjectStatus = run.status === 'SUCCESS' && sla.status !== 'BREACHED' ? 'SUCCESS' : (sla.status === 'BREACHED' ? 'SLA_BREACHED' : run.status);
  const summary = run.summary || {};
  const body = [
    'Wellness Pet Data Pipeline',
    'DAG: ' + run.dagId,
    'Run ID: ' + run.runId,
    'Load date: ' + run.loadDate,
    'Load mode: ' + (run.loadMode || 'INCREMENTAL'),
    'Status: ' + run.status,
    'SLA: ' + (sla.status || 'NOT_EVALUATED'),
    'Source records: ' + Number(summary.sourceRows || 0),
    'Loaded records: ' + Number(summary.loadedRows || 0),
    'Rejected records: ' + Number(summary.rejectedRows || 0),
    'Duration: ' + Math.round(Number(run.durationMs || 0) / 1000) + ' seconds',
    sla.sourceReadyAt ? 'Source ready at: ' + sla.sourceReadyAt : '',
    run.preflight && run.preflight.message ? 'Preflight: ' + run.preflight.message : '',
  ].filter(Boolean).join('\n');
  try {
    MailApp.sendEmail({ to: settings.alertEmail, subject: '[WPH][' + subjectStatus + '] ' + run.dagId + ' ' + run.loadDate, body: body });
    return { status: 'SENT', recipient: settings.alertEmail };
  } catch (error) {
    return { status: 'FAILED', message: error.message || String(error) };
  }
}
