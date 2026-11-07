function startDagRun(dagId, loadDate, options) {
  requirePipelineConfig_();
  validateLoadDate_(loadDate);
  if ([RAW_DAG_ID, STG_DAG_ID, SUPABASE_DAG_ID].indexOf(dagId) < 0) {
    throw new Error('Unknown DAG: ' + dagId);
  }
  if (!getDagStates_()[dagId]) {
    throw new Error('DAG นี้อยู่ในสถานะ Paused กรุณาเปิดสวิตช์ก่อน Run');
  }

  const runId = dagId + '__' + loadDate + '__' + Utilities.getUuid().slice(0, 8);
  const run = {
    runId: runId,
    dagId: dagId,
    loadDate: loadDate,
    status: 'RUNNING',
    startedAt: nowIso_(),
    finishedAt: null,
    options: options || {},
    loadMode: String((options || {}).loadMode || 'INCREMENTAL').toUpperCase(),
    entities: {},
  };
  run.preflight = preflightDag_(dagId, loadDate, run.options);
  if (dagId === SUPABASE_DAG_ID) requireSupabaseConfig_();
  if (run.preflight.status !== 'PASSED') {
    run.status = run.preflight.status;
    run.finishedAt = nowIso_();
    run.durationMs = Math.max(0, new Date(run.finishedAt).getTime() - new Date(run.startedAt).getTime());
    run.summary = summarizeResults_([]);
    run.sla = evaluateRunSla_(run);
    run.notification = sendRunNotification_(run);
    writeRunLog_(run);
    throw new Error('Preflight ' + run.preflight.status + ': ' + run.preflight.message);
  }
  saveActiveRun_(run);
  return { runId: runId, entities: getDagTasks_(dagId), startedAt: run.startedAt, preflight: run.preflight };
}

function runDagEntity(runId, entity) {
  const run = getActiveRun_(runId);
  if (!run) throw new Error('Run not found: ' + runId);
  if (getDagTasks_(run.dagId).indexOf(entity) < 0) throw new Error('Unknown task: ' + entity);

  const taskStarted = new Date();
  let result;
  const settings = getOperationalSettings_();
  const maxAttempts = Math.max(1, Number(settings.maxRetries || 0) + 1);
  let attempt = 0;
  let lastError = null;
  while (attempt < maxAttempts && !result) {
    attempt += 1;
    try {
      if (run.options && run.options.testScenario === 'VALIDATION' && entity === 'customers') {
        throw new Error('Simulated schema validation error: customers.email has invalid type');
      }
      if (run.options && run.options.testScenario === 'TRANSIENT' && entity === getDagTasks_(run.dagId)[0] && attempt === 1) {
        throw new Error('Simulated service unavailable (503)');
      }
      result = run.dagId === RAW_DAG_ID
        ? generateRawEntity_(run, entity)
        : run.dagId === STG_DAG_ID
          ? stageEntity_(run, entity)
          : loadSupabaseTask_(run, entity);
    } catch (error) {
      lastError = error;
      if (!isRetryablePipelineError_(error) || attempt >= maxAttempts) break;
      Utilities.sleep(Math.min(4000, 1000 * Math.pow(2, attempt - 1)));
    }
  }
  if (!result) {
    result = { entity: entity, status: 'FAILED', sourceRows: 0, loadedRows: 0, rejectedRows: 0, message: lastError ? (lastError.message || String(lastError)) : 'Unknown task error' };
  }

  const taskFinished = new Date();
  result.startedAt = taskStarted.toISOString();
  result.finishedAt = taskFinished.toISOString();
  result.durationMs = taskFinished.getTime() - taskStarted.getTime();
  result.attemptCount = attempt;
  result.retryCount = Math.max(0, attempt - 1);
  applyTaskQualityMetrics_(result, run.options, entity);
  run.entities[entity] = result;
  saveActiveRun_(run);
  return result;
}

function finishDagRun(runId, clientResults) {
  const run = getActiveRun_(runId);
  if (!run) throw new Error('Run not found: ' + runId);

  (clientResults || []).forEach(function (result) {
    if (result && result.entity) run.entities[result.entity] = result;
  });

  const results = getDagTasks_(run.dagId).map(function (entity) {
    return run.entities[entity] || {
      entity: entity,
      status: 'NOT_RUN',
      sourceRows: 0,
      loadedRows: 0,
      rejectedRows: 0,
    };
  });
  const hasFailure = results.some(function (row) {
    return ['FAILED', 'BLOCKED', 'NOT_RUN'].indexOf(row.status) >= 0;
  });

  run.status = hasFailure ? 'FAILED' : 'SUCCESS';
  run.finishedAt = nowIso_();
  run.durationMs = Math.max(0, new Date(run.finishedAt).getTime() - new Date(run.startedAt).getTime());
  run.summary = summarizeResults_(results);
  run.sla = evaluateRunSla_(run);

  if (run.dagId === RAW_DAG_ID && !hasFailure) {
    finalizeRawPartition_(run, results);
  }
  if (run.dagId === STG_DAG_ID && !hasFailure) {
    finalizeStgPartition_(run, results);
  }

  run.notification = sendRunNotification_(run);
  if (run.dagId === SUPABASE_DAG_ID) writeSupabaseRunAudit_(run);
  writeRunLog_(run);
  deleteActiveRun_(runId);
  return run;
}

function generateRawEntity_(run, entity) {
  const config = requirePipelineConfig_();
  const rawRoot = DriveApp.getFolderById(config.rawFolderId);
  const partition = getOrCreateFolder_(rawRoot, 'load_date=' + run.loadDate);
  const fileName = entity + '.csv';
  const existing = findFile_(partition, fileName);
  const overwrite = Boolean(run.options && run.options.overwrite);

  if (existing && !overwrite) {
    const existingRows = Math.max(0, Utilities.parseCsv(existing.getBlob().getDataAsString('UTF-8')).length - 1);
    return {
      entity: entity,
      status: 'SKIPPED',
      sourceRows: existingRows,
      validRows: existingRows,
      loadedRows: existingRows,
      rejectedRows: 0,
      message: 'ไฟล์มีอยู่แล้วและไม่ได้เลือก Overwrite',
    };
  }

  const scale = Math.max(1, Math.min(10, Number(run.options && run.options.scale) || 1));
  const rows = generateMockRows_(entity, run.loadDate, scale);
  const headers = Object.keys(WPH_SCHEMAS[entity].columns);
  const csv = toCsv_([headers].concat(rows.map(function (row) {
    return headers.map(function (header) { return row[header]; });
  })));

  upsertTextFile_(partition, fileName, csv, 'text/csv');
  return {
    entity: entity,
    status: 'SUCCESS',
    sourceRows: rows.length,
    validRows: rows.length,
    loadedRows: rows.length,
    rejectedRows: 0,
    message: 'สร้าง Mock CSV สำเร็จ',
  };
}

function stageEntity_(run, entity) {
  const config = requirePipelineConfig_();
  const rawRoot = DriveApp.getFolderById(config.rawFolderId);
  const stgRoot = DriveApp.getFolderById(config.stgFolderId);
  const rawPartition = findFolder_(rawRoot, 'load_date=' + run.loadDate);
  const stgPartition = getOrCreateFolder_(stgRoot, 'load_date=' + run.loadDate);
  const quarantine = getOrCreateFolder_(stgPartition, '_quarantine');
  const fileName = entity + '.csv';
  const sourceFile = findFile_(rawPartition, fileName);

  if (!sourceFile) throw new Error('ไม่พบไฟล์ต้นทาง ' + fileName);

  const sourceText = sourceFile.getBlob().getDataAsString('UTF-8');
  const sourceHash = sha256_(sourceText);
  const manifest = readJsonFile_(stgPartition, '_stg_manifest.json', { entities: {} });
  const targetFile = findFile_(stgPartition, fileName);
  const previous = manifest.entities[entity];
  const force = Boolean(run.options && (run.options.force || run.loadMode === 'FULL'));

  if (previous && previous.sourceHash === sourceHash && targetFile && !force) {
    return {
      entity: entity,
      status: 'SKIPPED',
      sourceRows: previous.sourceRows || 0,
      loadedRows: previous.loadedRows || 0,
      rejectedRows: previous.rejectedRows || 0,
      message: 'Checksum ตรงกับไฟล์ที่เคยโหลดแล้ว',
    };
  }
  if (previous && previous.sourceHash !== sourceHash && targetFile && !force) {
    return {
      entity: entity,
      status: 'BLOCKED',
      sourceRows: 0,
      loadedRows: 0,
      rejectedRows: 0,
      message: 'ต้นทางเปลี่ยนหลังเคยโหลด กรุณาเลือก Force reload',
    };
  }

  const parsed = Utilities.parseCsv(sourceText);
  if (!parsed.length) throw new Error('ไฟล์ว่างเปล่า');
  const headers = parsed[0].map(function (value) { return String(value).trim(); });
  const validation = validateCsvRows_(entity, headers, parsed.slice(1));
  const metadataHeaders = ['_batch_id', '_source_file', '_ingested_at'];
  const ingestedAt = nowIso_();
  const stagedRows = validation.validRows.map(function (row) {
    return row.concat([run.runId, fileName, ingestedAt]);
  });
  const stagedCsv = toCsv_([headers.concat(metadataHeaders)].concat(stagedRows));
  upsertTextFile_(stgPartition, fileName, stagedCsv, 'text/csv');

  if (validation.invalidRows.length) {
    const quarantineCsv = toCsv_([
      headers.concat(['_rejection_reason', '_batch_id', '_source_file', '_rejected_at'])
    ].concat(validation.invalidRows.map(function (item) {
      return item.row.concat([item.reason, run.runId, fileName, ingestedAt]);
    })));
    upsertTextFile_(quarantine, fileName, quarantineCsv, 'text/csv');
  } else {
    trashFileIfExists_(quarantine, fileName);
  }

  const result = {
    entity: entity,
    status: validation.validRows.length ? 'SUCCESS' : 'FAILED',
    sourceRows: parsed.length - 1,
    validRows: validation.validRows.length,
    loadedRows: validation.validRows.length,
    rejectedRows: validation.invalidRows.length,
    sourceHash: sourceHash,
    message: validation.invalidRows.length
      ? 'โหลดแถวที่ผ่านและส่งแถวผิดไป Quarantine'
      : 'Validate และโหลดเข้า STG สำเร็จ',
  };
  manifest.dagId = STG_DAG_ID;
  manifest.loadDate = run.loadDate;
  manifest.updatedAt = ingestedAt;
  manifest.entities[entity] = result;
  writeJsonFile_(stgPartition, '_stg_manifest.json', manifest);
  return result;
}

function validateCsvRows_(entity, headers, rows) {
  const schema = WPH_SCHEMAS[entity];
  const expectedHeaders = Object.keys(schema.columns);
  const missing = expectedHeaders.filter(function (name) { return headers.indexOf(name) < 0; });
  const extra = headers.filter(function (name) { return expectedHeaders.indexOf(name) < 0; });
  if (missing.length || (!schema.allow_extra_columns && extra.length)) {
    throw new Error('Header ไม่ตรง Schema | missing=' + missing.join(',') + ' extra=' + extra.join(','));
  }

  const indexes = {};
  headers.forEach(function (name, index) { indexes[name] = index; });
  const seenPrimaryKeys = {};
  const validRows = [];
  const invalidRows = [];

  rows.forEach(function (row) {
    const reasons = [];
    expectedHeaders.forEach(function (name) {
      const rule = schema.columns[name];
      const value = row[indexes[name]] == null ? '' : String(row[indexes[name]]).trim();
      if (rule.required && value === '') reasons.push(name + ': required');
      if (value !== '' && rule.max_length && value.length > rule.max_length) {
        reasons.push(name + ': max_length=' + rule.max_length);
      }
      if (value !== '' && !isValidType_(value, rule.type)) reasons.push(name + ': invalid ' + rule.type);
    });

    const pk = (schema.primary_key || []).map(function (name) {
      return String(row[indexes[name]] == null ? '' : row[indexes[name]]).trim();
    }).join('|');
    if (pk && seenPrimaryKeys[pk]) reasons.push('duplicate primary key: ' + pk);
    if (pk) seenPrimaryKeys[pk] = true;

    if (reasons.length) invalidRows.push({ row: row, reason: reasons.join('; ') });
    else validRows.push(row);
  });
  return { validRows: validRows, invalidRows: invalidRows };
}

function isValidType_(value, type) {
  if (type === 'integer') return /^-?\d+$/.test(value);
  if (type === 'decimal') return /^-?\d+(\.\d+)?$/.test(value);
  if (type === 'boolean') return /^(true|false|1|0)$/i.test(value);
  if (type === 'date') return /^\d{4}-\d{2}-\d{2}$/.test(value) && !isNaN(Date.parse(value + 'T00:00:00Z'));
  if (type === 'timestamp') return !isNaN(Date.parse(value));
  return true;
}

function finalizeRawPartition_(run, results) {
  const config = requirePipelineConfig_();
  const root = DriveApp.getFolderById(config.rawFolderId);
  const partition = getOrCreateFolder_(root, 'load_date=' + run.loadDate);
  writeJsonFile_(partition, '_batch_manifest.json', {
    dagId: run.dagId,
    runId: run.runId,
    loadDate: run.loadDate,
    status: 'SUCCESS',
    createdAt: run.finishedAt,
    files: results,
  });
  upsertTextFile_(partition, '_SUCCESS', '', 'text/plain');
}

function finalizeStgPartition_(run, results) {
  const config = requirePipelineConfig_();
  const root = DriveApp.getFolderById(config.stgFolderId);
  const partition = getOrCreateFolder_(root, 'load_date=' + run.loadDate);
  upsertTextFile_(partition, '_SUCCESS', JSON.stringify({
    runId: run.runId,
    loadDate: run.loadDate,
    completedAt: run.finishedAt,
    summary: summarizeResults_(results),
  }, null, 2), 'application/json');
}

function summarizeResults_(results) {
  return results.reduce(function (summary, row) {
    summary.entities += 1;
    summary.sourceRows += Number(row.sourceRows || 0);
    summary.loadedRows += Number(row.loadedRows || 0);
    summary.rejectedRows += Number(row.rejectedRows || 0);
    summary.expectedLoadedRows += Number(row.expectedLoadedRows || 0);
    summary.recordDifference += Number(row.recordDifference || 0);
    summary[row.status] = (summary[row.status] || 0) + 1;
    return summary;
  }, { entities: 0, sourceRows: 0, loadedRows: 0, rejectedRows: 0, expectedLoadedRows: 0, recordDifference: 0 });
}

function saveActiveRun_(run) {
  CacheService.getScriptCache().put('run:' + run.runId, JSON.stringify(run), 21600);
}

function getActiveRun_(runId) {
  const value = CacheService.getScriptCache().get('run:' + runId);
  return value ? JSON.parse(value) : null;
}

function deleteActiveRun_(runId) {
  CacheService.getScriptCache().remove('run:' + runId);
}

function writeRunLog_(run) {
  const config = requirePipelineConfig_();
  const stgRoot = DriveApp.getFolderById(config.stgFolderId);
  const logFolder = getOrCreateFolder_(stgRoot, '_logs');
  writeJsonFile_(logFolder, run.runId + '.json', run);
}

function listRecentRuns_(limit) {
  return readRunLogs_(limit).map(function (run) {
    return {
      runId: run.runId,
      dagId: run.dagId,
      loadDate: run.loadDate,
      status: run.status,
      startedAt: run.startedAt,
      finishedAt: run.finishedAt,
      durationMs: run.durationMs == null ? null : run.durationMs,
      loadMode: run.loadMode || 'INCREMENTAL',
      sla: run.sla || { status: 'NOT_EVALUATED' },
      summary: run.summary || {},
    };
  });
}

function getMonitoringData(dagId) {
  return getMonitoringData_(dagId || '');
}

function getMonitoringData_(dagId) {
  const allRuns = readRunLogs_(50);
  const runs = dagId ? allRuns.filter(function (run) { return run.dagId === dagId; }) : allRuns;
  const monitoring = {
    selectedDag: dagId || '',
    totalRuns: runs.length,
    successRuns: 0,
    failedRuns: 0,
    successRate: 0,
    sourceRows: 0,
    loadedRows: 0,
    rejectedRows: 0,
    rejectionRate: 0,
    latestRunAt: null,
    dagStats: [],
    entityStats: [],
    recentFailures: [],
    dailyTrend: [],
    runTrend: [],
    taskRuns: [],
    taskSeries: [],
  };
  const dags = {};
  const entities = {};
  const daily = {};

  runs.forEach(function (run) {
    const summary = run.summary || {};
    if (run.status === 'SUCCESS') monitoring.successRuns += 1;
    else monitoring.failedRuns += 1;
    monitoring.sourceRows += Number(summary.sourceRows || 0);
    monitoring.loadedRows += Number(summary.loadedRows || 0);
    monitoring.rejectedRows += Number(summary.rejectedRows || 0);
    if (!monitoring.latestRunAt || String(run.finishedAt) > String(monitoring.latestRunAt)) {
      monitoring.latestRunAt = run.finishedAt;
    }

    const trendDate = run.loadDate || String(run.startedAt || '').slice(0, 10);
    if (trendDate) {
      if (!daily[trendDate]) {
        daily[trendDate] = { date: trendDate, runs: 0, success: 0, failed: 0, sourceRows: 0, loadedRows: 0, rejectedRows: 0, successRate: 0 };
      }
      const day = daily[trendDate];
      day.runs += 1;
      day[run.status === 'SUCCESS' ? 'success' : 'failed'] += 1;
      day.sourceRows += Number(summary.sourceRows || 0);
      day.loadedRows += Number(summary.loadedRows || 0);
      day.rejectedRows += Number(summary.rejectedRows || 0);
    }

    if (!dags[run.dagId]) {
      dags[run.dagId] = { dagId: run.dagId, runs: 0, success: 0, failed: 0, loadedRows: 0, rejectedRows: 0, durationTotalMs: 0, durationCount: 0, avgDurationMs: null, lastDurationMs: null, lastStatus: null, lastRunAt: null };
    }
    const dag = dags[run.dagId];
    dag.runs += 1;
    dag[run.status === 'SUCCESS' ? 'success' : 'failed'] += 1;
    dag.loadedRows += Number(summary.loadedRows || 0);
    dag.rejectedRows += Number(summary.rejectedRows || 0);
    if (run.durationMs != null && Number.isFinite(Number(run.durationMs))) {
      dag.durationTotalMs += Number(run.durationMs);
      dag.durationCount += 1;
    }
    if (!dag.lastRunAt || String(run.finishedAt) > String(dag.lastRunAt)) {
      dag.lastRunAt = run.finishedAt;
      dag.lastStatus = run.status;
      dag.lastDurationMs = run.durationMs != null && Number.isFinite(Number(run.durationMs)) ? Number(run.durationMs) : null;
    }

    Object.keys(run.entities || {}).forEach(function (entityName) {
      const result = run.entities[entityName];
      if (!entities[entityName]) {
        entities[entityName] = { entity: entityName, runs: 0, success: 0, failed: 0, skipped: 0, rejectedRows: 0, durationTotalMs: 0, durationCount: 0, avgDurationMs: null, lastDurationMs: null, maxDurationMs: null, lastStatus: null, lastRunAt: null };
      }
      const entity = entities[entityName];
      entity.runs += 1;
      if (result.status === 'SUCCESS') entity.success += 1;
      else if (result.status === 'SKIPPED') entity.skipped += 1;
      else entity.failed += 1;
      entity.rejectedRows += Number(result.rejectedRows || 0);
      if (result.durationMs != null && Number.isFinite(Number(result.durationMs))) {
        entity.durationTotalMs += Number(result.durationMs);
        entity.durationCount += 1;
        entity.maxDurationMs = entity.maxDurationMs == null ? Number(result.durationMs) : Math.max(entity.maxDurationMs, Number(result.durationMs));
      }
      const resultTime = result.finishedAt || run.finishedAt;
      if (!entity.lastRunAt || String(resultTime) > String(entity.lastRunAt)) {
        entity.lastRunAt = resultTime;
        entity.lastStatus = result.status;
        entity.lastDurationMs = result.durationMs != null && Number.isFinite(Number(result.durationMs)) ? Number(result.durationMs) : null;
      }
      if (['FAILED', 'BLOCKED'].indexOf(result.status) >= 0 && monitoring.recentFailures.length < 10) {
        monitoring.recentFailures.push({
          runId: run.runId,
          dagId: run.dagId,
          entity: entityName,
          status: result.status,
          message: result.message || '',
          phase: run.dagId === RAW_DAG_ID ? 'EXTRACT' : run.dagId === STG_DAG_ID ? 'VALIDATE_LOAD' : 'TRANSFORM_LOAD',
          retryCount: Number(result.retryCount || 0),
          attemptCount: Number(result.attemptCount || 1),
          sourceFile: result.sourceFile || (run.dagId === SUPABASE_DAG_ID ? 'STG/load_date=' + run.loadDate : entityName + '.csv'),
          finishedAt: resultTime,
        });
      }
    });
  });

  monitoring.successRate = monitoring.totalRuns ? Math.round(monitoring.successRuns / monitoring.totalRuns * 1000) / 10 : 0;
  monitoring.rejectionRate = monitoring.sourceRows ? Math.round(monitoring.rejectedRows / monitoring.sourceRows * 10000) / 100 : 0;
  monitoring.dagStats = Object.keys(dags).sort().map(function (key) {
    const dag = dags[key];
    dag.avgDurationMs = dag.durationCount ? Math.round(dag.durationTotalMs / dag.durationCount) : null;
    return dag;
  });
  monitoring.entityStats = Object.keys(entities).sort().map(function (key) {
    const entity = entities[key];
    entity.avgDurationMs = entity.durationCount ? Math.round(entity.durationTotalMs / entity.durationCount) : null;
    return entity;
  });
  monitoring.dailyTrend = Object.keys(daily).sort().slice(-14).map(function (key) {
    const day = daily[key];
    day.successRate = day.runs ? Math.round(day.success / day.runs * 1000) / 10 : 0;
    return day;
  });
  monitoring.runTrend = runs.slice().sort(function (a, b) {
    return String(a.startedAt).localeCompare(String(b.startedAt));
  }).slice(-14).map(function (run) {
    const summary = run.summary || {};
    return {
      runId: run.runId,
      dagId: run.dagId,
      loadDate: run.loadDate,
      startedAt: run.startedAt,
      status: run.status,
      loadedRows: Number(summary.loadedRows || 0),
      rejectedRows: Number(summary.rejectedRows || 0),
      durationMs: run.durationMs == null ? null : Number(run.durationMs),
    };
  });
  if (dagId) {
    const taskRuns = runs.slice().sort(function (a, b) {
      return String(a.startedAt).localeCompare(String(b.startedAt));
    }).slice(-14);
    monitoring.taskRuns = taskRuns.map(function (run) {
      return {
        runId: run.runId,
        loadDate: run.loadDate,
        startedAt: run.startedAt,
        finishedAt: run.finishedAt,
        loadMode: run.loadMode || 'INCREMENTAL',
        status: run.status,
        durationMs: run.durationMs == null ? null : Number(run.durationMs),
      };
    });
    monitoring.taskSeries = getDagTasks_(dagId).map(function (entityName) {
      return {
        entity: entityName,
        instances: taskRuns.map(function (run) {
          const result = (run.entities || {})[entityName];
          return {
            runId: run.runId,
            loadDate: run.loadDate,
            startedAt: result && result.startedAt ? result.startedAt : run.startedAt,
            finishedAt: result && result.finishedAt ? result.finishedAt : run.finishedAt,
            status: result ? result.status : 'NOT_RUN',
            durationMs: result && result.durationMs != null ? Number(result.durationMs) : null,
            sourceRows: result ? Number(result.sourceRows || 0) : 0,
            loadedRows: result ? Number(result.loadedRows || 0) : 0,
            rejectedRows: result ? Number(result.rejectedRows || 0) : 0,
            retryCount: result ? Number(result.retryCount || 0) : 0,
            attemptCount: result ? Number(result.attemptCount || 1) : 0,
            reconciliationStatus: result ? result.reconciliationStatus || '' : '',
            message: result ? result.message || '' : '',
          };
        }),
      };
    });
  }
  return monitoring;
}

function readRunLogs_(limit) {
  const config = getPipelineConfig_();
  if (!config.stgFolderId) return [];
  try {
    const stgRoot = DriveApp.getFolderById(config.stgFolderId);
    const logFolder = findFolder_(stgRoot, '_logs');
    if (!logFolder) return [];
    const files = logFolder.getFiles();
    const runs = [];
    while (files.hasNext()) {
      const file = files.next();
      if (!/\.json$/i.test(file.getName())) continue;
      try {
        runs.push(JSON.parse(file.getBlob().getDataAsString('UTF-8')));
      } catch (ignore) {}
    }
    return runs.sort(function (a, b) {
      return String(b.startedAt).localeCompare(String(a.startedAt));
    }).slice(0, limit || 10);
  } catch (ignore) {
    return [];
  }
}

function getOrCreateFolder_(parent, name) {
  const existing = findFolder_(parent, name);
  return existing || parent.createFolder(name);
}

function findFolder_(parent, name) {
  const folders = parent.getFoldersByName(name);
  return folders.hasNext() ? folders.next() : null;
}

function findFile_(folder, name) {
  const files = folder.getFilesByName(name);
  return files.hasNext() ? files.next() : null;
}

function upsertTextFile_(folder, name, content, mimeType) {
  trashFileIfExists_(folder, name);
  return folder.createFile(Utilities.newBlob(content, mimeType || 'text/plain', name));
}

function trashFileIfExists_(folder, name) {
  const files = folder.getFilesByName(name);
  while (files.hasNext()) files.next().setTrashed(true);
}

function readJsonFile_(folder, name, fallback) {
  const file = findFile_(folder, name);
  if (!file) return fallback;
  return JSON.parse(file.getBlob().getDataAsString('UTF-8'));
}

function writeJsonFile_(folder, name, value) {
  return upsertTextFile_(folder, name, JSON.stringify(value, null, 2), 'application/json');
}

function sha256_(text) {
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8)
    .map(function (byte) { return ('0' + ((byte + 256) % 256).toString(16)).slice(-2); })
    .join('');
}

function toCsv_(rows) {
  return rows.map(function (row) {
    return row.map(function (value) {
      const text = value == null ? '' : String(value);
      return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
    }).join(',');
  }).join('\r\n') + '\r\n';
}

function validateLoadDate_(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(value || ''))) {
    throw new Error('Load date ต้องอยู่ในรูปแบบ YYYY-MM-DD');
  }
}
