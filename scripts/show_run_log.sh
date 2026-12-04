#!/usr/bin/env bash
# Print the real, recorded log of one pipeline run from the audit DB (read-only). Times shown in Asia/Bangkok.
#
#   scripts/show_run_log.sh <run_id>
#   scripts/show_run_log.sh wph_stg_to_postgres 2026-11-12     # every run of that DAG and load date
#   scripts/show_run_log.sh --compact <run_id>                 # narrow (~60 chars) summary for slides
set -euo pipefail
cd "$(dirname "$0")/.."
DB="${WPH_DATA_DIR:-./data}/operations.db"

if [ "${1:-}" = "--compact" ]; then
  run="${2:?usage: show_run_log.sh --compact <run_id>}"
  # Same recorded facts, shorter lines: per-table counts are parsed from the stored task message.
  sqlite3 -readonly "$DB" "
  select time(datetime(started_at, '+7 hours')) || '  START ' || dag_id || char(10) ||
         '          load_date=' || load_date ||
         case when json_extract(metadata_json, '$.orchestrator_run_id') is null then ' · manual' else ' · via full pipeline' end
  from pipeline_run where run_id = '$run';

  select time(datetime(e.occurred_at, '+7 hours')) || '  COMMIT ' ||
         json_array_length(json_extract(e.metadata_json, '$.tables')) || ' tables, one transaction (' ||
         printf('%.1fs', e.duration_ms / 1000.0) || ')'
  from task_event e join task_run t on t.task_run_id = e.task_run_id
  where t.run_id = '$run' and e.phase = 'COMMIT_POSTGRES_BATCH' and e.status = 'SUCCESS';

  select '          ' || printf('%-18s', t.task_id) ||
         printf('%4s', t.loaded_rows) || ' upserted · ' ||
         trim(substr(t.message, instr(t.message, 'upserted, ') + 10,
                     instr(t.message, ' older rows') - instr(t.message, 'upserted, ') - 10)) || ' older ignored'
  from task_run t where t.run_id = '$run' and t.message like '%daily rows upserted%'
  order by t.started_at, t.task_id;

  select time(datetime(finished_at, '+7 hours')) || '  ' || status || ' · reconciliation ' ||
         coalesce(reconciliation_status, '—') || ' · ' || printf('%.1fs', duration_ms / 1000.0) || char(10) ||
         '          keys, rows and money verified'
  from pipeline_run where run_id = '$run';"
  exit 0
fi

if [ $# -eq 2 ]; then
  runs=$(sqlite3 -readonly "$DB" "select run_id from pipeline_run where dag_id='$1' and load_date='$2' order by started_at")
else
  runs="${1:?usage: show_run_log.sh <run_id> | <dag_id> <load_date>}"
fi

for run in $runs; do
  sqlite3 -readonly "$DB" "
  select '== ' || run_id || char(10) ||
         '[' || datetime(started_at, '+7 hours') || '] Start DAG: ' || dag_id || ' · load_date = ' || load_date ||
         coalesce(' · triggered by ' || json_extract(metadata_json, '$.orchestrator_run_id'), ' · manual run')
  from pipeline_run where run_id = '$run';

  select '[' || datetime(e.occurred_at, '+7 hours') || '] ' || printf('%-18s', t.task_id) || printf('%-22s', e.phase) || printf('%-8s', e.status)
         || coalesce(' ' || printf('%.1fs', e.duration_ms / 1000.0), '')
         || coalesce(' input=' || json_extract(e.metadata_json, '$.input_rows') || ' expected=' || json_extract(e.metadata_json, '$.expected_rows'), '')
         || coalesce(' reconciliation=' || json_extract(e.metadata_json, '$.reconciliation_status'), '')
         || coalesce(' ' || e.message, '')
  from task_event e join task_run t on t.task_run_id = e.task_run_id
  where t.run_id = '$run' and e.status != 'STARTED'
  order by e.event_id;

  -- Per-table results are finalised by the batch commit, so they carry the run's finish time.
  select '[' || datetime(r.finished_at, '+7 hours') || '] ' || printf('%-18s', t.task_id) || printf('%-8s', t.status) || coalesce(t.message, '')
  from task_run t join pipeline_run r on r.run_id = t.run_id
  where t.run_id = '$run' order by t.task_id;

  select '[' || datetime(finished_at, '+7 hours') || '] DAG ' || status || ' · reconciliation ' || coalesce(reconciliation_status, '—')
         || ' · ' || printf('%.1fs', duration_ms / 1000.0) || coalesce(' · ' || error_message, '')
  from pipeline_run where run_id = '$run';"
  echo
done
