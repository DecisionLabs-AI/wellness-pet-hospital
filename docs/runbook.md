# Local demo runbook

## Current SQLite destination

1. Set `WPH_DWH_DESTINATION=sqlite` in `.env`, then `./run.sh`.
2. Run RAW→STG if necessary. Then run `wph_stg_to_sqlite` for the data date.
3. Open task Logs: require BUILD_CURRENT, UPSERT_SQLITE, RECONCILE_SQLITE,
   COMMIT_SQLITE and READ_BACK_SQLITE to pass.
4. `/api/warehouse` shows all nine table counts and last verified cutoffs.
5. For source errors, correct RAW, rerun that RAW→STG entity, then Retry the
   failed DWH task. Never delete DBs or hide negative Mock timings.

SQLite writes local `data/warehouse.db`; it never writes Drive DWH or Supabase.
`data/operations.db` retains Log/Retry history. Rerun is a bounded historical
rebuild followed by keyed upsert/prune, with a transaction per table, not all nine.
Use INTEGER `*_cents` for exact SQL money sums. No automatic source repair,
full SCD2, new cross-table FK validation or 60-second performance guarantee.

The old CSV-export instructions below apply only when that mode is explicitly enabled.

## Employee Type 1 (manual demo)

- Keep the original `employees.csv` and its RAW/STG headers unchanged. No new
  source, new mock batch or scheduler is needed.
- Open `wph_stg_to_sqlite`, select the latest completed STG date, select only
  `dim_employee`, then **Run selected**. Historical STG consolidation still runs;
  this is keyed upsert, not a watermark-only incremental load.
- Expect `employee_id` as the only employee PK, one row per employee, latest
  role/home branch/name/status, and no active `effective_*` / `is_current` fields.
- With a recognized legacy warehouse, this manual task performs the one-time
  table migration. Logs include `ENSURE_EMPLOYEE_TYPE1`, the usual upsert and
  readback phases. `_dim_employee_before_type1` preserves the old rows internally.
  Do not delete the warehouse or archived backfill output to resolve a mismatch.
- Opening the app alone does not migrate existing data. After successful reload,
  the warehouse report records `dimension_strategy=SCD_TYPE_1`. Historical run
  logs retain their original schema/context. Do not claim historical role/branch
  analysis: old facts now join to current employee attributes.
- Retry after correcting a source or fixing a failed check. Pre-commit failures
  restore the old table/report; a fresh-read failure after commit must be retried
  and must not be presented as a rolled-back transaction.
- Only SQLite's recognized legacy schema has this migration path. A separately
  provisioned Supabase schema requires its own reviewed migration; do not run it
  as part of this local demo change.

## Start

From the project root:

```bash
./run.sh
```

Open `http://127.0.0.1:8000`. UI and API are served by the same process.
`start.command` is the macOS double-click shortcut. `APP_PORT` changes the port;
`WPH_RELOAD=1 ./run.sh` enables Python code reload for development only.

## Connect existing Drive data

1. Configure the RAW/STG folder IDs and OAuth mode in your local `.env`.
2. Keep the OAuth Desktop client in `.secrets/oauth_client.json`.
3. If credentials have expired, ask the project administrator to renew local Google
   Application Default Credentials. The reviewer quick start does not require Drive.
4. Restart `./run.sh` after changing settings.
5. Inspect `GET /api/storage/status` to check the selected storage adapters.

Never paste credential values into GitHub, screenshots or a notebook submission.

## Normal demonstration

1. Place the 18 source CSV files in `load_date=YYYY-MM-DD/` under the configured RAW root.
2. Match file names/headers to `app/pipeline/schemas.json`.
3. Open `wph_raw_to_stg`, choose that load date and press **Run DAG**.
4. Keep **Auto-refresh** on; it polls status every two seconds. **Refresh** also works when polling is paused.
5. Confirm the terminal status and `Source = Loaded + Rejected`.
   RAW → STG processes up to 3 files at once. Every file is fully validated
   first; if any file fails, no STG file is written and the rest show BLOCKED.
   Only transient I/O errors are retried automatically (3 attempts); fix schema
   or data errors in RAW, then press Retry. Retry reruns only failed or blocked
   files and is refused if a previously successful RAW file has changed since.
   `wph_stg_to_postgres` and CRM Daily Ops refuse to start until all 18 STG
   files for the date are verified (run metadata `stg_batch` has the details).
6. Click a task square for paths, checksum, log and duration.
7. Run `wph_stg_to_sqlite` separately for the same date.
8. Verify six dimensions and three facts in `Drive/dwh/load_date=YYYY-MM-DD/`.
   The legacy DAG ID `wph_stg_to_sqlite` is retained for history compatibility;
   `WPH_DWH_DESTINATION=drive` is now the default and never writes to Supabase.
9. Open a task's Logs tab: `READ_STG`, `TRANSFORM`, `VALIDATE_DWH`, `WRITE_DWH`,
   `READ_BACK_DWH`, `RECONCILE_DWH`, `WRITE_RECONCILIATION_REPORT` must pass.
   The reconciliation event contains source/expected/actual rows and financial
   control totals. `<table>.reconciliation.json` records the verified run ID,
   time, count, totals and content hash. The DB retains older attempt events.
10. Schema failures happen before the task writes output. Fix STG/upstream RAW
    and retry the affected task; do not remove validation just to obtain SUCCESS.
    If readback fails, inspect the failed step and retry; an old report belongs
    to its recorded run ID and must not be treated as proof of the new attempt.

### DWH destination

For a full initial cumulative build choose the latest completed STG load date.
The selected day's exports remain in `load_date=.../`; the cumulative results go
to `dwh/current/`. There are nine current CSVs, not one file mixing all tables.
Inspect `RECONCILE_CURRENT` and the current JSON report for included `source_dates`,
`as_of_date`, expected/actual unique rows, replaced-key observations and exact
financial controls. Initial/repeated builds read validated source history; they
do not simply append yesterday's CSV. Old-date corrections rebuild through the
previous current cutoff, so newer data is not rolled back. A transaction-key
collision fails before that task publishes current; fix source IDs/FKs, do not
silently add the load date to identifiers. A missing previously included STG
partition also fails rather than dropping history. Source/STG are never rewritten.

One current table's first/last pet visits cover the included history. A retry is
still per task. Concurrent DWH runs across different dates are rejected while a
current publication is active. Wait for all nine tasks to succeed before using
the complete dataset; the nine files are not a database transaction.

The existing `dwh` folder must be beside `stg`, or configure
`WPH_GOOGLE_DRIVE_DWH_FOLDER_ID`. Missing/ambiguous folders and access errors fail
visibly. No folder is created during access checks. Reruns replace only files in
the chosen load-date partition. They do not delete RAW/STG or other date folders.
For an offline test use `WPH_DWH_DESTINATION=local`; for Supabase use `supabase`
explicitly. Credentials alone no longer switch destinations. Supabase readback
is business-key scoped, not a comparison against the whole historical table.

Unchanged sources may legitimately show `SKIPPED`. That is not a new load or a
failure. Green indicates success, amber indicates skipped/blocked, and red
indicates failure; inspect the label rather than relying only on color.

## Correct a source and retry

1. Open **Monitoring → Root-cause Alerts → View details**.
2. Read the cause/fix and inspect technical details if necessary.
3. Correct the RAW file in the same load-date partition.
   If any row fails validation, none of that file is loaded. The log lists row
   numbers, columns and error codes; no quarantine file is required. Existing STG
   remains unchanged, so do not run the mart DAG until the RAW retry succeeds.
4. Use **Re-run this task** for one entity, or select checkboxes and press **Run selected**.
5. Use **Retry failed** to rerun failed/blocked tasks from the selected run.
6. Confirm the new attempt and reconciliation. Historical failed runs remain in the audit trail.

Current RAW preflight is batch-gated: when retrying all selected files, all their
headers must pass before they load. Selecting a single corrected task checks that
selected task only. Do not delete audit records to make the demo look successful.

## Processing Mode (Settings)

**Settings** in the Data Operations sidebar holds the Processing Mode and **Apply to DAGs** checkboxes for the four
operational DAGs (stored on the server; only the Data Platform role can change them). A DAG uses Force Reprocess only
if Force Reprocess is selected and that DAG is checked; otherwise Incremental. `wph_pet_model_score` is excluded.

| DAG | Incremental (default) | Force Reprocess |
|---|---|---|
| `wph_raw_to_stg` | unchanged, verified files SKIPPED | every file revalidated and rewritten (`checksum_match_ignored`) |
| `wph_stg_to_postgres` | rows identical to the warehouse are not re-upserted | every row of the load date re-upserted by key in one atomic transaction |
| `wph_crm_daily_ops` | identical queue not republished (SKIPPED) | queue recomputed from verified data + existing scores and republished |
| `wph_full_pipeline` | children run Incremental | all three children inherit Force |

Force never bypasses validation, the 18-file batch gate, older-load protection, key-collision checks, reconciliation,
CRM window checks or RBAC. Re-running is idempotent (same content). The mode is captured when a run is queued (Run
History "Mode" column), so saving only affects later runs. Resume Pipeline reuses the verified STG batch.

## CRM Daily Ops: historical reprocessing (execution vs publication)

Any valid historical load date can be reprocessed (CRM Daily Ops or Full Pipeline, either processing mode). The run
validates verified DWH coverage, recomputes "returned since scoring" for that date and saves the result to
`data/crm/queue_history/<snapshot_id>/<load_date>.json`. Publication to the active queue is separate:

| Situation | Execution | Publication |
|---|---|---|
| Date newer than the active queue | SUCCESS | Published — active queue updated |
| Same date, Incremental, identical result | SUCCESS (task SKIPPED) | Not republished — active queue already identical |
| Same date, Force Reprocess | SUCCESS | Published — active queue updated |
| Date older than the active queue | SUCCESS | Not published — newer active queue preserved |
| Date before the active scoring cutoff | SUCCESS with the newest verified older snapshot | Not published — historical scoring snapshot |

The active queue is never replaced by older data (the guard remains in `publish_queue`). Scores, priorities, staff
reviews and scoring snapshots are only read. The run detail shows Execution / Publication / Active CRM queue; Run History
marks unpublished runs.

## Resume a failed full pipeline

When `wph_full_pipeline` fails (for example RAW → STG is missing a file), downstream stages stay BLOCKED. A child
retry fixes the child run only; it never changes the failed parent. To continue:

1. Correct the source and use **Retry failed** in the failed child run (`wph_raw_to_stg`).
2. Open `wph_full_pipeline` and select the failed run. The **Recovery** panel shows the child retries linked to the
   failed stage, STG batch readiness (all 18 files and checksums) and the resume plan (Reuse / Run per stage).
3. Press **Resume pipeline** (enabled only when the STG batch is verified). It creates a new full-pipeline run
   linked to the failed one (`parent_run_id`, attempt 2): RAW → STG is re-verified and reused, then
   `wph_stg_to_postgres` and `wph_crm_daily_ops` run with their normal gates. PostgreSQL is reused only if it had
   committed and STG has not changed since. Model scoring is never triggered.
4. The failed run stays FAILED in history and links to its resume. Only the newest full-pipeline run for a load
   date can be resumed; a resume is refused while any pipeline/warehouse run is active.

API: `GET /api/runs/{run_id}/resume` (status and plan) and `POST /api/runs/{run_id}/resume` (platform role).
E2E check on an isolated stack: `scripts/e2e_resume_setup.py` + `scripts/verify_resume_browser.mjs`.

## Stale status

- Turn on **Auto-refresh**, or press **Refresh**.
- Check the last-updated time. An update error means the displayed status may be stale.
- If frontend assets changed, use `Cmd+Shift+R`.
- Restarting the Python process interrupts in-memory workers. Startup marks stale
  queued/running records failed; then retry the interrupted run.

## Read Monitoring

- Default scope is **latest load date / All DAGs**. Use the date input to inspect
  another partition; **Latest date** resets the date to automatic selection.
- The four health cards count each task once, using its most recent attempt on
  that load date. Successful retries replace old failed states; historical runs
  remain in Run history and the duration chart.
- Click a health card to inspect its task list. The default task panel shows only
  current failures, with View details and Retry task actions.
- The two DAG cards describe the latest **run**, including how many tasks were
  selected. A partial task retry is not presented as a full 18-task batch.
- In DAG detail, Run status is next to Load date / Run DAG. Numeric summary
  cards appear only for terminal results, not placeholder zeroes during a run.
  Real zero results (for example no rejected rows) remain visible. Preflight
  failures with unknown row counts do not present those counts as zero.
- The duration chart defaults to **Across load dates** independently of the
  health snapshot. Switch to **Selected load date**, or choose Last 10 / 25 / 50
  runs per DAG. The DAG grid also has a 10 / 25 / 50 history selector; use its
  horizontal scrollbar to inspect older columns. These controls never delete logs.
  The dashed line is the **60-second performance target per DAG run**, configured
  through `WPH_MONITOR_TARGET_SECONDS`. It is separate from `WPH_SLA_SECONDS` and
  does not fail an otherwise successful job.
- Switch **DAG runs / Task runs** inside the duration chart. **All tasks** shows
  one horizontal bar per task: its own median, sorted slowest first. Click a bar
  to select that task. A single task shows one vertical bar per run and a blue
  dashed **Median duration** line. Click a run bar to open its details and logs.
  The median uses measured SUCCESS / FAILED attempts in the chosen history
  window; an even sample uses the average of its two middle values. It is a
  comparison baseline, not an SLA, KPI target or failure threshold. No global
  median is drawn across tasks with different workloads.
  Skipped checks and missing durations never enter the median. Individual task
  view can show skipped checks separately in grey. Older untimed failures remain
  N/A and inspectable. Queue timing is not recorded, so no queue segments or
  queued median are invented. The task inspector uses the same calculation.
  New task timing includes active preflight plus execution time, excluding time
  waiting for other files. Historical timing values are not recomputed.
- Source versus STG uses the latest RAW run only. It does not combine row counts
  from both stages or compare dimension/fact row counts with source records.
- Auto-refresh checks every 15 seconds on DAGs and DAG detail. Monitoring is
  manual-only: use Refresh or change filters to update it. An idle/unrun DAG is
  neutral, not failed.
- **Alert Log** defaults to **All alerts**, preserving original failures after a
  successful retry. Use Active or Resolved to filter events, View log to inspect
  the original run/task, and Retry task for current active failures. Blocked task
  events are available through Include blocked tasks. Pagination retains older
  events; it does not delete them.

### Where logs are stored

`data/operations.db` is the persistent local SQLite audit store. Every rerun
creates a new `pipeline_run` plus `task_run` attempts. New step boundaries append
to `task_event`: phase, STARTED / SUCCESS / FAILED, timestamp, measured duration
and counts. They are visible in each task's Logs tab. RAW steps include source
read, schema check, checksum check, validation/cleaning, write and reconciliation.
Mart steps include source schema/data validation, transformation, analytical
schema validation, destination write, real readback and reconciliation. Supabase
upsert/readback runs only in explicit Supabase mode. A skipped RAW task has no
write/upsert event. Monetary event fields are control totals, never row-level PII.

Step metadata does not contain source cell values or credentials. Older attempts
have summaries but no historical step events; these are explicitly labelled
without fabricating timestamps or zero durations. No automatic retention/deletion
is configured. Back up the SQLite file when moving the demo to another computer.

## Regression check before presenting

```bash
bash scripts/check.sh
```

No live Drive/Supabase data is changed by these tests. A passing check does not
prove credentials, remote permissions, public-holiday data or production scale.

## SLA Monitoring (Monitoring page)

Targets are local time (`WPH_TIMEZONE`, default Asia/Bangkok) on the delivery date = load date + 1
(`WPH_SLA_DELIVERY_OFFSET_DAYS`): Source Delivery 08:00, Data Availability 08:15, CRM Availability 08:30
(`WPH_SLA_SOURCE_DELIVERY_TIME`, `WPH_SLA_DATA_AVAILABILITY_TIME`, `WPH_SLA_CRM_AVAILABILITY_TIME`).
Checks run only when Monitoring opens, the load date changes, or **Run SLA check** is pressed.

- Source arrival = storage metadata (Drive `createdTime`). A file replaced after the pipeline first read it
  has no first-delivery time; only "available by first pipeline read" is known.
- Data/CRM completion = committed and reconciled runs (all 9 DWH tables; verified Daily Ops queue).
  Failed or partial runs never count.
- Without an arrival/completion time, only observations by SLA checks are used (first seen complete, last
  seen incomplete). They are shown as observations, never as arrival times; otherwise the status is UNKNOWN.
- A breach observed before recovery stays LATE. Cause separates upstream delay from pipeline processing
  beyond the 15-minute window between targets.
