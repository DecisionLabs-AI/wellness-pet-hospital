# Pipeline runbook

## Open the app for review

Use the [Reviewer quick start](../README.md#reviewer-quick-start-local-no-cloud-credentials) to run locally with Python 3.11 and `.venv-platform`. No cloud credentials are needed to sign in and inspect DAGs. A fresh checkout does not contain input files, historical runs or a warehouse.

## Run a configured demo

1. In your private `.env`, configure Google Drive RAW/STG access, PostgreSQL with `WPH_DWH_DESTINATION=postgres` and `WPH_POSTGRES_SCHEMA=dbt_core`, and the demo accounts. Keep credentials outside Git. Ask the project administrator to renew Google credentials if access has expired.
2. Put all 18 schema-aligned CSVs under the RAW partition `load_date=YYYY-MM-DD`. Use a load date covered by the demo data. CRM Daily Ops requires verified warehouse coverage and a suitable verified scoring snapshot.
3. Sign in as Data Platform, open `wph_full_pipeline`, select that load date, and press **Run DAG**. It runs RAW → STG → PostgreSQL → CRM Daily Ops. If preparing a new scoring snapshot, run scoring separately after the required warehouse data is available.
4. Check **Run History** and Task Details for the recorded execution result, source/target counts and validation. A successful PostgreSQL run can legitimately upsert zero rows. The warehouse uses PostgreSQL; local SQLite stores operational logs.

## Correct a source and retry

A file with a missing or invalid header fails independently. Other valid files may be written to STG or skipped if unchanged and verified. PostgreSQL and CRM stay blocked until all 18 STG files verify. Correct the source, then use **Re-run this task** to target one file, or **Retry failed** for failed/blocked tasks from the selected run. An invalid replacement never overwrites valid STG. A child retry does not restart the parent.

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

## Monitoring and test commands

Use **Monitoring** for pipeline state and alerts; open **Details / Logs** for the recorded task decision, validation, and checksum where available. Use **Run History** to distinguish the original failure from a retry or resume. Run history is stored locally in `data/operations.db`.

```bash
PYTHONPATH=.:tests .venv-platform/bin/python -m unittest discover -s tests
for f in tests/*.cjs; do node --test "$f"; done
```

Use only a disposable local PostgreSQL instance for integration tests that require a test DSN. Test results do not verify live credentials or remote permissions.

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
