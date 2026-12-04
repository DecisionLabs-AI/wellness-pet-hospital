# Wellness Pet Hospital — Data Platform

Local Web App for demonstrating **RAW → STG → analytical mart**, with an
Airflow-inspired operations UI. One Python process serves both UI and API.
No Docker or separate frontend build is required.

## Reviewer quick start (local, no cloud credentials)

Requires Python 3.11. From the repository root:

```bash
python3.11 -m venv .venv-platform
.venv-platform/bin/python -m pip install -r requirements-postgres.txt
cp -n .env.example .env
.venv-platform/bin/python -m scripts.portal_credentials
```

Choose three different local-only passwords (at least 12 characters). Replace
the empty `WPH_LOGIN_USERS` and `WPH_SESSION_SECRET` entries in your **local**
`.env` with the two lines printed by the script. Then run:

```bash
WPH_ENV=demo WPH_SECURE_COOKIES=false WPH_DWH_DESTINATION=sqlite WPH_POSTGRES_DSN= bash run.sh
```

Open [Sign in](http://127.0.0.1:8000/login), choose **Data Platform**, and click
**Sign in**. The localhost role selector can autofill the demo login. This blank
installation lets you inspect the UI and DAG definitions; it does **not** ship
with input batches, historical runs, Drive credentials, or a PostgreSQL warehouse.
Running the full pipeline requires those dependencies; see
[the demo runbook](docs/demo-portal.md). Never commit the generated `.env`.

## Run

```bash
./run.sh
```

Open **http://127.0.0.1:8000**. On macOS, `start.command` is the double-click shortcut.
The first run creates `.venv` and `.env` if needed. It does not replace an existing `.env`.

Prepare your schema-aligned CSV files, then run these DAGs for the same load date:

1. `wph_raw_to_stg` — validate 18 entities, load only fully valid files and reconcile counts.
2. `wph_stg_to_sqlite` — validate STG, transform **6 dimensions + 3 facts**,
   upsert into local `data/warehouse.db`, then read back and reconcile.
   Old Supabase-named run history moves to this DAG without deleting run IDs,
   task attempts, errors or retry links. Old destination paths remain unchanged.

## SQL Explorer (local, read-only)

Open **SQL Explorer** in the sidebar. Select a Dim/Fact table to see its columns,
then click **Preview 100 rows**, or enter SQL and click **Run query** (Ctrl/⌘ + Enter).
Examples include visits by date, sales by branch and fact row counts.

The **Data source** selector above Tables switches between **DWH — SQLite**,
**STG — Staging CSV** and **RAW — Source CSV**. RAW/STG use the existing configured
Google Drive (or local demo) storage and list actual `load_date=YYYY-MM-DD`
partitions. Select a date, then an entity to view the CSV header and first 100
rows. SQL stays available for DWH only; CSV preview never imports or changes data.
Missing source files are explicitly labelled. Source row counts are read only
when that file is previewed, not guessed from run logs. Preview supports UTF-8
CSV up to 10 MB; malformed/oversized files show an error. Metadata columns in STG
are shown as they appear in the CSV. Column types are labelled CSV text, not
inferred SQL types. Switching a zone/date clears prior results.

- Reads the current local `data/warehouse.db`, not a historical Drive snapshot.
- Only the six Dimensions and three Facts are accessible; internal state and
  `operations.db` are excluded. SQL/results are not saved.
- One read-only SELECT/WITH statement; no DML, DDL, PRAGMA, ATTACH or extension/file functions.
- Maximum 500 returned rows, 3 seconds execution, bounded SQL/cell/response sizes.
  The displayed row count is returned rows, not a total of all matching rows.
- No database or tables are created by the explorer. Run STG → DWH first if missing.
- Queries may display customer information. Keep the app on localhost; this is
  not an authenticated public database console.

## SQLite — current demo destination

```text
Google Drive RAW → Google Drive STG → Python ETL → data/warehouse.db
Web App / API → data/operations.db (run/task logs, unchanged)
```

Set `WPH_DWH_DESTINATION=sqlite` in `.env`, then start `./run.sh`.
No new package, DB account, service-role key or Docker is needed. Existing Drive
authentication is still required. SQLite mode never writes Supabase or Drive CSV
exports; it backs up a verified SQLite snapshot to Drive after successful loads.
Existing cloud CSV outputs are not deleted or imported without STG validation.

### Fixed Google Drive DWH for Colab

After a successful SQLite run, the app makes a consistent snapshot with SQLite's
Backup API, validates all nine tables/reports and checks database integrity.
Only nine verified tables covering the same source dates/cutoff can be backed up.
It updates `dwh/warehouse.db`, downloads the binary and compares SHA-256, then
updates `dwh/metadata.json` with the verified file URL, cutoff, table counts and
hash. No new Run ID folders are created. Existing `sqlite_backups` files remain
untouched for recovery. Reruns update the same file IDs/links on Drive.
The Web App shows a **Download warehouse.db** link and task Logs record
`BACKUP_SQLITE_DRIVE`. A backup error fails the final task with `BackupError`;
local SQL rows remain committed. Retry that task to retry publication safely.
A partial/mixed-cutoff mart does not replace the previous complete backup.
Drive does not support a transaction across the two files: readers must compare
the downloaded DB hash against metadata.json and retry later if they differ.
Failed publication attempts restore and verify the previous file pair when one
exists. A network failure can also prevent restoration; this is logged FAILED,
never treated as a verified publication.

The Drive DWH folder must exist and be writable by the configured Google account
(existing sibling `dwh`, or `WPH_GOOGLE_DRIVE_DWH_FOLDER_ID`). Sharing is unchanged.
Only the warehouse is backed up, not credentials or `operations.db` run logs.

To continue on another machine: download the verified `.db` and check its hash
against `metadata.json`; stop the Web App, retain any existing local database as a
backup, and place the downloaded file at `data/warehouse.db` before starting.
Use `PRAGMA integrity_check` to confirm `ok`. Google Drive is backup storage,
not a live SQLite server. Restore is manual; startup never overwrites a local DB.
Drive RAW/STG access must still be configured separately on the new machine.

For Colab: share the `dwh` folder with the teammate (Viewer is sufficient), add
a shortcut to their My Drive named `dwh`, then mount Drive. Copy
`/content/drive/MyDrive/dwh/warehouse.db` to `/content/warehouse.db`, check its
SHA-256 against `/content/drive/MyDrive/dwh/metadata.json`, and open the local
copy with SQLite read-only. Do not open the mounted Drive DB as a live database.
The fixed file contains all six dimensions and three facts; no Run ID is needed.

Each task consolidates historical STG partitions through the selected date (or
the last accepted newer cutoff), deduplicates by business key, and uses
`ON CONFLICT DO UPDATE`. Keys absent from the **entire rebuilt proposal** are
deleted inside the same transaction. A missing row in just one daily snapshot
does not imply deletion. This is a bounded-history rebuild, not CDC.

Before commit, SQL readback checks schema, unique keys, rows, normalized full
content and source-derived financial totals. Failure rolls back that table's
writes and report. A fresh read-only connection verifies committed rows again.

- `data/operations.db`: existing operational Log/Retry history.
- `data/warehouse.db`: six dimensions, three facts and internal `_warehouse_state`
  reports/cutoffs. `/api/warehouse` shows read-only counts and verification reports.
- Task Logs show `BUILD_CURRENT`, `UPSERT_SQLITE`, `RECONCILE_SQLITE`,
  `COMMIT_SQLITE`, `READ_BACK_SQLITE`.
- Currency is decimal TEXT plus exact INTEGER `*_cents`. For exact SQL totals,
  use `SUM(net_amount_cents)` and format cents afterwards, not SUM of decimal TEXT.
- Primary keys are indexed. Dimension references still use source IDs; this does
  not implement surrogate-key remapping, full SCD2 or new cross-table FK checks.
- `dim_employee` uses **SCD Type 1** keyed only by `employee_id`: latest included
  snapshot wins, reruns update in place, and facts retain employee IDs. Historical
  role/branch versions are not kept in the active dimension. The old effective
  date/current-version fields are removed from its analytical contract, not from
  source CSV. A recognized legacy SQLite table is migrated only on an explicit
  employee load, within that table's transaction, with old rows retained in
  `_dim_employee_before_type1`. See `docs/runbook.md` before the first reload.
- Transactions are per table, **not all nine together**. Consume the complete
  mart only after nine tasks pass. Retry only the corrected task in the UI.
- Keep the DB local, not in a shared/Drive-sync folder. This is a local demo,
  not a multi-user online service. Invalid Mock timestamps remain errors.

The first historical rebuild can take minutes reading Drive. Changing to SQLite
does not promise a 60-second SLA. Historical runs retain original destinations.

## Legacy CSV export modes (optional, not the default)

Explicit `WPH_DWH_DESTINATION=drive` uses Google Drive `dwh` beside `stg`.
Or set `WPH_GOOGLE_DRIVE_DWH_FOLDER_ID` explicitly. Legacy output is partitioned:

```text
dwh/load_date=YYYY-MM-DD/
  dim_date.csv, dim_branch.csv, dim_customer.csv, dim_pet.csv, dim_employee.csv, dim_product.csv
  fct_visits.csv, fct_invoice_lines.csv, fct_payments.csv
  <table>.reconciliation.json
```

Rerunning a date replaces that date's files, not appends rows. RAW/STG files are
not modified by this DAG. This is a partitioned CSV analytical export, not a
database or full historical SCD2/upsert implementation.

### Cumulative DWH for dashboards

`dwh/current/` contains **one cumulative CSV per table** (six dimensions and three
facts), plus `<table>.reconciliation.json`. Dashboards should read these nine
current CSVs, not just one day's export. This section applies only to CSV mode.

For the chosen load date, the DAG discovers STG partitions up to that date,
validates/transforms them, and rebuilds current from source. Latest partition wins
by business key. Repeated snapshots are not added twice. Correcting/removing a
transaction in an old STG file is reflected on rerun. An old-date rerun retains
the previously included newer dates; it cannot roll the cumulative table back.
Previously included partitions disappearing is an error, not silent deletion.

Facts reject transaction IDs reused for different identities. `dim_pet` first/last
visits span the included history, and age ranges use the latest included date.
For this small demo, consolidation is a **bounded historical rebuild**, not CDC
or an incremental database engine. STG snapshots are cached within one run, and
Drive source reads use at most four independent HTTP clients. Only one DWH run
may publish current at a time. RAW runs keep their existing concurrency.

Current is read back and checked for unique keys, rows, full normalized content
and source-derived financial controls before a task succeeds. In task Logs,
`BUILD_CURRENT`, `WRITE_CURRENT`, `READ_BACK_CURRENT`, `RECONCILE_CURRENT` and
`WRITE_CURRENT_REPORT` show the real phases. The target link points to current.
Current monetary expectations use the winning business-key source rows, not
sums of repeated daily snapshots. Daily exports remain available for audit.

Publication is verified per table, **not atomic across all nine tables**. Only use
the complete mart after all nine tasks pass; a failed/in-progress run can leave
tables at different cutoffs. A report's content hash must match its CSV. This
demo does not infer source-system deletions from a missing master record or
implement full SCD2 history.

`WPH_DWH_DESTINATION=drive` never writes Supabase even if credentials exist.
Use `local` for offline `data/dwh`, or explicitly choose `supabase` for DB upsert
and business-key-scoped readback. No silent fallback on missing credentials.

Before writing: validate STG columns, required values, types, lengths, duplicate
PKs and partition metadata; validate analytical output against `dwh_schemas.json`.
After writing: download persisted output and compare count, business keys, full
normalized content and financial control totals using `Decimal`. A mismatch is
FAILED and logged; SUCCESS requires verified readback, not just a successful write.
For `dim_date`, source and output counts may differ legitimately. Financial
controls compare invoice-detail sales/cost/margin and payment amounts to their
own STG sources; they do not assert that invoiced revenue equals cash collected.

## Where to work

```text
app/
  main.py                 API routes and frontend entry point
  config.py               Server-side configuration
  db.py                   Operational run/task audit (SQLite)
  storage.py              Local and Google Drive adapters
  pipeline/
    registry.py           DAGs, tasks and dependencies
    runner.py             Execute, track and retry tasks
    current_dwh.py        Cumulative rebuild, key audit and CSV readback
    sqlite_dwh.py         Transactional SQLite upsert, verification and reports
    schema.py             Shared validation and normalization
    schemas.json          Source contracts for all 18 entities
    dwh_schemas.json      Output contracts for 6 dimensions + 3 facts
    tasks/
      raw_to_stg.py       Whole-file validation, error log and STG
      stg_to_dwh.py  Validate, transform, write and reconcile DWH
  static/                 HTML, CSS and frontend JavaScript
tests/                    Isolated regression tests and tiny test fixtures
docs/                     Architecture and demo runbook
scripts/check.sh          Run all regression checks
archive/colab/            Preserved older prototype; not used by this app
```

`__pycache__`, `.venv` and `.DS_Store` are hidden in VS Code Explorer, not deleted.
Runtime data and credentials remain on disk and are excluded from Git/search.

## Check before presenting

```bash
bash scripts/check.sh
```

Uses standard Python `unittest` and Node's built-in test runner. No extra test
framework is required. Tests use temporary local files/SQLite databases and mock
Supabase requests; they never run your live Drive/Supabase pipeline.

For consistent formatting (development tools only):

```bash
ruff format app tests
npx prettier@3.6.2 --write 'app/static/*' 'tests/*.cjs'
```

Ruff formatting was applied with `0.14.4`. Formatting tools are not required to run the app.

## Documentation

- [Architecture and current limitations](docs/architecture.md)
- [Drive setup, demo and recovery runbook](docs/runbook.md)
- [Archived Colab prototype](archive/README.md)

## Credentials and deployment

Keep actual settings in `.env`; use `.env.example` only as a blank template.
Keep the OAuth client in `.secrets/oauth_client.json`. Never submit these files,
OAuth tokens or a Supabase service-role key with the project.

The sidebar's `Production` label is presentation text, **not production readiness**.
Keep this demo on localhost; public hosting requires authentication, authorization
and further operational hardening.
