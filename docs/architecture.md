# Application architecture

This is a small, single-process **local presentation application**, not an
installation of Apache Airflow. Airflow-inspired controls operate our Python
runner. No Docker, Redis, broker or separate frontend build is required.

## Active code and ownership

| Component            | File                                    | Responsibility                                                           |
| -------------------- | --------------------------------------- | ------------------------------------------------------------------------ |
| HTTP entry point     | `app/main.py`                           | API routes and static frontend delivery                                  |
| Settings             | `app/config.py`                         | Server-side `.env` settings                                              |
| Storage              | `app/storage.py`                        | Local / Google Drive file adapters                                       |
| Operational audit    | `app/db.py`                             | SQLite run/task history                                                  |
| DAG definitions      | `app/pipeline/registry.py`              | Task names, dependencies, code-view mapping                              |
| Orchestration        | `app/pipeline/runner.py`                | Queuing, execution, checksum lookup, task status and retry lineage       |
| Data contract        | `app/pipeline/schemas.json`             | Expected columns, PK, required values, types and lengths for 18 entities |
| Shared validation    | `app/pipeline/schema.py`                | Header checks and row-level normalization/validation                     |
| RAW → STG            | `app/pipeline/tasks/raw_to_stg.py`      | Whole-file validation, metadata, error log and row reconciliation        |
| STG → DWH            | `app/pipeline/tasks/stg_to_dwh.py` | STG/output contracts, six dimensions, three facts, destination readback and financial reconciliation |
| Frontend             | `app/static/`                           | DAG list, runs, monitoring and read-only source view                     |
| Regression suite     | `tests/`                                | Synthetic fixtures, temporary local storage/DB and mocked network calls  |
| Historical prototype | `archive/colab/`                        | Preserved but not used by the current Web App                            |

## Data flow

```text
Google Drive RAW (or local files)
  load_date=YYYY-MM-DD/<entity>.csv
       ↓
wph_raw_to_stg
  preflight → validate / normalize whole file → STG or failure log → counts / audit
       ↓
Google Drive STG (or local files)
       ↓
wph_stg_to_sqlite
  validate historical Drive STG → dimensions → dependent facts → local SQLite warehouse.db → readback/reconcile
```

The user runs the two DAGs separately for the same load date. The application does
not automatically trigger the second DAG when the first finishes.

## Important current semantics

- Default destination is now SQLite (`WPH_DWH_DESTINATION=sqlite`). It uses
  keyed upsert/prune of a fully validated historical proposal, one transaction
  per table, plus exact INTEGER cents for monetary aggregation. Local
  `warehouse.db` is separate from `operations.db`. Previous CSV instructions
  below describe explicit legacy export modes, not current default behavior.

- RAW preflight currently uses **batch-wide gating**: one bad/missing/empty source
  file blocks the other selected RAW tasks. The test suite locks down this current
  policy. Entity-level fault isolation is a separate behavior change, not part of
  repository cleanup.
- Within a run, tasks execute **sequentially**. The thread pool can run different
  runs; it does not make the entity grid a parallel task scheduler.
- Source headers must match `schemas.json`, including order and nullable column
  headers. Required cell values, data types, lengths and in-file duplicate PKs are
  checked separately.
- RAW → STG validates the complete file before any STG write. If even one row is
  invalid, the task fails and leaves existing STG unchanged. There is no partial
  load, reject-rate tolerance or new quarantine file. The log identifies invalid
  row numbers, column names and error codes (first 50 invalid rows), without cell values.
- `source_rows = loaded_rows + rejected_rows` uses **file-level rejection**:
  a file containing 100 rows and 3 invalid rows reports source 100, loaded 0,
  rejected 100. The message separately reports the 3 invalid rows. The other 97
  are held back, not silently dropped or classified as individually invalid.
- Existing quarantine files/columns are retained only for historical compatibility;
  current runs neither create nor delete those files. Old runs keep their original counts.
- Checksums identify unchanged source content for the same entity/load date.
  Successful prior results with zero rejected rows may be marked `SKIPPED`;
  legacy partial loads are not reused. This is not source-system CDC.
  The current skip lookup trusts previous output metadata, so a manually deleted
  output needs separate recovery handling.
- Retrying an entity creates a new run with a parent link and incremented attempt.
  It is not an automatic transient-error retry/backoff system.
- Dimension/fact row counts can differ from source counts. Do not sum RAW, STG and
  mart row volumes as if they were independent business records.
- `dim_employee` is **SCD Type 1**: one row per `employee_id`, latest included
  STG partition wins. Role, home branch, licence and active status are updated
  in place. `effective_from`, `effective_to` and `is_current` are not in its
  active DWH contract. Facts keep their existing employee-ID references; a
  historical visit joined to this dimension sees the employee's latest attributes,
  not necessarily their role/branch at the time of that visit. No SCD2 claim.
- Opening a legacy SQLite warehouse does not migrate it. The next explicit
  `dim_employee` load can replace the recognized old composite-key table from
  the validated full-history proposal. It retains old rows in internal
  `_dim_employee_before_type1` and commits schema/data/report together. A failed
  pre-commit check rolls everything back. Unknown schema drift, incomplete
  coverage, an existing archive or physical FK dependencies require review.
  Fresh readback still happens after commit, as with other tables.
- Current mart transformations use source IDs for several dimension references.
  Drive DWH exports preserve these business-ID references. They are not verified
  surrogate-key mappings for a separately provisioned Supabase schema.
- DWH output uses the existing `dwh` sibling of STG, or an explicit DWH folder ID.
  Each successful task downloads its persisted rows, validates the output schema
  and checks row count, business keys, content and source-derived financial totals.
  The runner requires the task's readback reconciliation flag before marking
  DWH reconciliation PASSED. Monetary comparisons use Decimal, not float sums.
  Invoice line totals check quantity × unit price − line discount; this does not
  reconcile invoice-header tax/discount or enforce payment/bill balance rules.
- The default Drive destination does not POST Supabase. Explicit Supabase mode
  requires credentials and checks readback scoped to the submitted business keys.
  Destination verification is per task, not an atomic transaction over all nine
  tables. Failed readback may leave output requiring retry; failure is not SUCCESS.
- `dim_date.is_public_holiday` is currently a placeholder (`False`), not a verified
  Thai public-holiday calendar.
- No performance results at millions of records are claimed by the fixture tests.
- Monitoring scopes current state and charts to one load date. Its task counters
  use the latest attempt per DAG/task, not the sum of all attempts. The current
  alert list hides failures superseded by a newer successful attempt without
  changing historical audit rows. Its 60-second duration target is a warning,
  not an execution failure or a change to the configured SLA.

## Security boundary

`.env`, `.secrets/`, OAuth tokens and private keys are not source code and must not
be committed or submitted. Keep `.env.example` empty of credentials. The server
holds the Supabase service-role key; the UI does not receive it.

`Production` in the sidebar is a display label. This server has no production
authentication/authorization boundary and must remain bound to localhost for the
demo. It is not safe to expose publicly just because the label says Production.

## Testing boundary

`bash scripts/check.sh` runs Python `unittest` and Node's built-in test runner.
Tests create disposable files/SQLite databases and mock Supabase calls. They do
not invoke real OAuth, write to Google Drive or run jobs against your live DB.
UI tests cover state and generated markup, not a full graphical browser session.
