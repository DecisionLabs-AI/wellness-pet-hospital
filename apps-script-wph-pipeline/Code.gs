const APP_NAME = 'Wellness Pet Data Pipeline';
const RAW_DAG_ID = 'wph_mock_batch_generator';
const STG_DAG_ID = 'wph_raw_to_stg';
const SUPABASE_DAG_ID = 'wph_stg_to_supabase';
const CONFIG_KEY = 'WPH_PIPELINE_CONFIG';
const DAG_STATE_KEY = 'WPH_DAG_STATES';

function doGet() {
  return HtmlService.createTemplateFromFile('Index')
    .evaluate()
    .setTitle(APP_NAME)
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

function getInitialState() {
  const config = getPipelineConfig_();
  return {
    appName: APP_NAME,
    timezone: Session.getScriptTimeZone(),
    today: Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd'),
    entities: Object.keys(WPH_SCHEMAS),
    dagStates: getDagStates_(),
    config: config,
    configured: Boolean(config.rawFolderId && config.stgFolderId),
    supabase: getSupabasePublicConfig_(),
    operationalSettings: getOperationalSettings_(),
    recentRuns: listRecentRuns_(10),
    monitoring: getMonitoringData_(STG_DAG_ID),
  };
}

function setDagEnabled(dagId, enabled) {
  if ([RAW_DAG_ID, STG_DAG_ID, SUPABASE_DAG_ID].indexOf(dagId) < 0) {
    throw new Error('Unknown DAG: ' + dagId);
  }
  const states = getDagStates_();
  states[dagId] = Boolean(enabled);
  PropertiesService.getScriptProperties().setProperty(DAG_STATE_KEY, JSON.stringify(states));
  return { dagId: dagId, enabled: states[dagId], states: states };
}

function getDagStates_() {
  const defaults = {};
  defaults[RAW_DAG_ID] = true;
  defaults[STG_DAG_ID] = true;
  defaults[SUPABASE_DAG_ID] = true;
  const stored = PropertiesService.getScriptProperties().getProperty(DAG_STATE_KEY);
  if (!stored) return defaults;
  try {
    return Object.assign(defaults, JSON.parse(stored));
  } catch (ignore) {
    return defaults;
  }
}

function savePipelineConfig(rawFolderRef, stgFolderRef, supabaseUrl, supabaseServiceRoleKey, operationalSettings) {
  const rawFolderId = extractDriveId_(rawFolderRef);
  const stgFolderId = extractDriveId_(stgFolderRef);

  if (!rawFolderId || !stgFolderId) {
    throw new Error('กรุณาระบุ Folder ID หรือ Google Drive folder URL ให้ครบทั้ง RAW และ STG');
  }

  const rawFolder = DriveApp.getFolderById(rawFolderId);
  const stgFolder = DriveApp.getFolderById(stgFolderId);
  const config = {
    rawFolderId: rawFolderId,
    rawFolderName: rawFolder.getName(),
    stgFolderId: stgFolderId,
    stgFolderName: stgFolder.getName(),
    updatedAt: nowIso_(),
  };

  PropertiesService.getScriptProperties().setProperty(CONFIG_KEY, JSON.stringify(config));
  saveSupabaseCredentials_(supabaseUrl, supabaseServiceRoleKey);
  return Object.assign({}, config, {
    supabase: getSupabasePublicConfig_(),
    operationalSettings: saveOperationalSettings_(operationalSettings),
  });
}

function testPipelineConfig(rawFolderRef, stgFolderRef, supabaseUrl, supabaseServiceRoleKey) {
  const rawFolderId = extractDriveId_(rawFolderRef);
  const stgFolderId = extractDriveId_(stgFolderRef);
  const rawFolder = DriveApp.getFolderById(rawFolderId);
  const stgFolder = DriveApp.getFolderById(stgFolderId);
  const supabase = testSupabaseAccess_(supabaseUrl, supabaseServiceRoleKey);
  // A successful test confirms the credentials are valid, so persist them as
  // the active server-side configuration. This avoids a second secret entry.
  saveSupabaseCredentials_(supabaseUrl, supabaseServiceRoleKey);
  return {
    raw: { id: rawFolderId, name: rawFolder.getName() },
    stg: { id: stgFolderId, name: stgFolder.getName() },
    supabase: supabase,
  };
}

function getPipelineConfig_() {
  const stored = PropertiesService.getScriptProperties().getProperty(CONFIG_KEY);
  return stored ? JSON.parse(stored) : {
    rawFolderId: '',
    rawFolderName: 'gcp-dp-core-raw',
    stgFolderId: '',
    stgFolderName: 'gcp-dp-core-stg',
  };
}

function requirePipelineConfig_() {
  const config = getPipelineConfig_();
  if (!config.rawFolderId || !config.stgFolderId) {
    throw new Error('ยังไม่ได้ตั้งค่า Google Drive Folder ID ในหน้า Configuration');
  }
  return config;
}

function extractDriveId_(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  const match = text.match(/[-\w]{20,}/);
  return match ? match[0] : '';
}

function nowIso_() {
  return Utilities.formatDate(new Date(), "GMT", "yyyy-MM-dd'T'HH:mm:ss'Z'");
}

function getDagTasks_(dagId) {
  return dagId === SUPABASE_DAG_ID ? SUPABASE_TASKS.slice() : Object.keys(WPH_SCHEMAS);
}

// Run once from the Apps Script editor after adding the external_request scope.
// Google will show the authorization dialog for outbound HTTPS requests.
function authorizeExternalRequest() {
  ScriptApp.requireAllScopes(ScriptApp.AuthMode.FULL);
  const response = UrlFetchApp.fetch('https://www.google.com/generate_204', {
    method: 'get',
    muteHttpExceptions: true,
  });
  return 'External request permission authorized: HTTP ' + response.getResponseCode();
}

function include(filename) {
  return HtmlService.createHtmlOutputFromFile(filename).getContent();
}
