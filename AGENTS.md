# AGENTS.md — Wellness Pet Hospital data platform

Guidance for coding agents (Codex, Claude Code). Keep this file current: append to **Change log** whenever you
change behaviour, contracts, UI assets or operating procedures.

## System in one paragraph

FastAPI app (`app/main.py`) serves three role-gated web UIs and their APIs from one process. Pipeline:
Google Drive RAW (18 CSVs per `load_date=YYYY-MM-DD/`) → `wph_raw_to_stg` → Drive STG → `wph_stg_to_postgres`
(Supabase PostgreSQL, schema `dbt_core`, 6 dims + 3 facts) → `wph_crm_daily_ops`; monthly scoring
`wph_pet_model_score` (frozen Random Forest V4, never retrain). DAG/task/run audit lives in local SQLite
`data/operations.db` (not in Supabase). Supabase holds the warehouse plus per-table verified load reports in
`dbt_core._warehouse_state`.

| UI | Path / role | Files |
|---|---|---|
| Data Operations (DAGs, Run History, Monitoring + SLA, ML Observability) | `/` · platform | `app/static/index.html`, `app.js`, `sla.js`, `observability.js`, `data-quality.js`, `styles.css`, `sla.css`, `ml-observability.css` |
| Management | `/management` · business | `app/static/portal.html`, `portal.js`, `wellness-assistant.*` |
| OPS/CRM | `/crm` · crm | same portal files |

RBAC lives in `app/portal.py` (middleware; non-GET requests need a same-origin `Origin` header). All UIs are
vanilla JS with hand-written SVG/CSS charts. `dashboard/` is a legacy Streamlit CRM app (not linked; its
`data_loader.py` is still used to verify CRM snapshots).

## Run and test

- Python env: `.venv-platform` (Python 3.11, sklearn 1.6.1). `./run.sh` starts the app (default port 8000; the user
  often runs it on 8013). There is no `--reload`: restart the server after Python changes.
- Python tests: `PYTHONPATH=.:tests .venv-platform/bin/python -m unittest discover -s tests`
  (13 PostgreSQL tests skip unless `WPH_TEST_POSTGRES_DSN` points to a **local** disposable server).
- UI tests: `for f in tests/*.cjs; do node --test "$f"; done` (passing a directory to `node --test` fails).
- `scripts/check.sh` still points at the old `.venv`; use the commands above.
- Real run logs: `scripts/show_run_log.sh <run_id>` or `<dag_id> <load_date>`; `--compact <run_id>` for slides.

## Rules (learned the hard way)

1. **Cache-bust every changed static asset.** `index.html`/`portal.html` are `no-store`, assets are not. Bump the
   `?v=` token of every CSS/JS file you edit. A stale `styles.css` once rendered the ML page as raw text and a
   giant black SVG. Feature CSS lives in its own file versioned with its JS.
2. **Verify UI in real Chrome** against the running app (headless Chrome + CDP; see
   `scripts/verify_ml_observability_browser.mjs`). Tests alone are not acceptance. Wait ~1.5 s after the login
   page loads before clicking the demo role button (handlers attach late).
3. **Never fabricate data or timestamps.** SLA: storage metadata = arrival; SLA-check observations are labelled
   as observations; otherwise `UNKNOWN`. Slides/screenshots must use real logs or be labelled "Illustrative".
4. **Do not change** business logic, validation rules, RBAC, scoring, model files or run history unless asked.
   Supabase access from scripts: read-only (`connect(readonly=True)`); never print DSNs or secrets.
5. **Back up before editing** user-facing files: copy originals to `archive/backups/<topic>-<timestamp>/`.
6. Another agent session may edit this repo concurrently. Check `ls -lT` timestamps on files you touch and do not
   overwrite work you did not make.

## Key behaviours (current)

- **RAW → STG** (`app/pipeline/runner.py`, `tasks/raw_to_stg.py`): bounded file-level parallelism
  (`RAW_TO_STG_MAX_WORKERS = 3`); validate selected files, then write each valid file independently.
  A missing or invalid file fails its own task and cannot overwrite valid STG; it does not block sibling writes.
  Only transient I/O is auto-retried (3 attempts); schema/data errors need correction. An unchanged RAW checksum
  plus a verified STG output permits `SKIPPED`.
  "Retry failed" selects FAILED and BLOCKED tasks from the selected run (including BLOCKED tasks in legacy
  runs). "Re-run this task" selects one task. A child retry never changes the parent full-pipeline run.
- **Resume pipeline** (`runner.resume_plan` / `resume_full_pipeline`, `GET|POST /api/runs/{id}/resume`, UI
  `resume.js`): a FAILED full-pipeline run that is the newest for its load date can be resumed as a NEW full run
  (`parent_run_id` = failed run, metadata `resume_of`, `resume_plan`, `recovery_runs`; tasks attempt+1). RAW → STG is
  never re-run by a resume: it is reused only if `verify_stg_batch` passes (checked at queue and execution). PostgreSQL
  is reused only if it committed and no RAW task finished after it; otherwise it runs (keyed upsert). CRM Daily Ops
  runs unless reused with PostgreSQL. Same start guards as a full run (`_full_pipeline_start_guards`). Never scoring.
- **Downstream gate**: `verify_stg_batch(load_date)` must pass (all 18 files' latest attempts verified, no RAW
  run active) before `wph_stg_to_postgres` or CRM Daily Ops can queue or execute; RAW runs are refused while a
  PostgreSQL run for that date is queued/running.
  Each check downloads and hashes every STG and RAW file (full checksum, never metadata-only): one fresh Drive listing
  per zone + one request per file, 3 workers (`storage.read_partition_texts`, `runner._verify_stg_batch`). The
  PostgreSQL run prepares from the exact STG bytes its execution-time check verified (`verified_sources`, re-hashed
  before use; metadata `stg_source`), not a second download. Tests that bypass the gate patch `runner._verify_stg_batch`.
- **PostgreSQL writes**: `postgres_daily.bulk_upsert` = COPY into an ON COMMIT DROP staging table + one
  `INSERT … ON CONFLICT DO UPDATE` inside the 9-table transaction. `canonical_rows` returns a tagged list
  (`_CanonicalRows`); passing it back for the same table returns copies without re-validating (idempotent, proven on
  all 9 real tables). `validate_schema` = 4 catalog queries total; exact-money readback = 1 query per table.
- **Warehouse**: every table is loaded with `INSERT … ON CONFLICT (PK) DO UPDATE` (keyed upsert); all 9 tables
  commit in one transaction or roll back together. All dimensions are **SCD Type 1** (latest wins; older loads
  are ignored). `dim_employee` PK is `employee_id` only. `fct_payments` PK is `invoice_id`.
- **Scoring snapshots**: every run is preserved in `data/crm/runs/<snapshot_id>/`; `latest.json` is replaced
  atomically only after verification; an older cutoff can never replace a newer one. Manifest has
  `score_as_of_date` and `score_month`.
- **Processing Mode** (`app/pipeline/processing_mode.py`, table `platform_setting` keys `processing_mode` +
  `processing_mode_dags`, `GET|PUT /api/settings {processing_mode, apply_to_dags}`, platform role only; UI `settings.js`):
  scope = the 4 operational DAGs (never `wph_pet_model_score`). Effective mode per DAG = FORCE_REPROCESS only if selected
  AND checked. Captured into run metadata at queue time; full-pipeline children inherit the parent's mode. FORCE turns
  off only "unchanged → skip" shortcuts: RAW `_validate_file` checksum reuse; PostgreSQL `merge_daily(force=True)`
  re-upserts identical rows (older-load guard, key-collision check, atomic batch, reconciliation unchanged;
  `PostgresCurrentDwh(force=)` → `publish_batch/publish_daily(force=)`); CRM `publish_queue(force=True)` republishes an
  identical queue (window and newer-queue checks unchanged). All `force` params are keyword-only, default False.
- **CRM Daily Ops publication** (`tasks/crm_daily_ops.py`): execution (validate coverage, recompute returns, save
  `queue_history/<snapshot>/<date>.json`) is separate from publication (`queue.json`). Older than the active queue →
  SUCCESS + `NOT_PUBLISHED_NEWER_ACTIVE`; same date → UNCHANGED (incremental, task SKIPPED) or PUBLISHED (force); newer →
  PUBLISHED. Dates before the active cutoff use the newest VERIFIED older snapshot (`snapshot_for`, re-verified by
  `load_verified_snapshot`) and are never published. Run metadata `crm_publication`; full pipeline copies it.
- **SLA Monitoring** (`app/sla.py`, `/api/sla`, `POST /api/sla/check`): targets on load date + 1 at 08:00 / 08:15 /
  08:30 Asia/Bangkok, configurable via `WPH_SLA_*`. Manual checks only (no scheduler/alerts).
  UI (`sla.js`): 3 compact cards + summary table (SLA / Target / Actual / Delay / Status) + collapsible source
  files; no timeline. Display labels only: ON TIME → MET, BREACHED → LATE (red, "still open"); the backend status
  is kept in the pill's `title`. Actual times carry a **Recorded** (stored time) or **Observed** (SLA-check
  observation, not arrival) badge.

- **Model Health & Lifecycle Monitoring** (`app/model_health.py`, `model_health` in `/api/ml-observability`, UI
  `model-health.js/css`; renamed from "Retraining Decision" 2026-11-27, it also replaces the old "Feature and model health" section): evidence only; never retrains, schedules or changes scoring, CRM or thresholds. Feature drift =
  NOT_EVALUATED (no training reference distribution exists; user decision 2026-11-27). Prediction drift = PSI (10 bins,
  floor 1e-4) of all scored pets' risk vs the earliest hash-verified snapshot of the same model file + branch, only
  against a LATER score month. Performance = the documented V3.1 target (handover `07_documentation/personalized_target_v3_1_report.md`,
  `personalized_ml_v4_report.md`): 0 = qualifying return (COMPLETED + SERVICE line, all branches) on/before last visit +
  floor(threshold); 1 = crossing day reached; else censored. Requires contiguous verified daily loads after the cutoff and
  that the warehouse reproduces the snapshot's `qualifying_visits_asof.csv`; metrics (PR-AUC = average precision, P/R/F1
  at the artifact threshold) only when ≥ 80% and ≥ 100 pets resolved. Statuses Healthy / Monitor / Review for Retraining /
  Insufficient Evidence; all thresholds are proposed policy (`POLICY`).

- **Data as of** (portal header, one indicator per dashboard, `DD MMM YYYY`): Management = `data_as_of` from
  `/api/management` = `management.verified_coverage()` (all 9 `_warehouse_state` reports PASSED → earliest
  `as_of_date`, else `—`). CRM = published `queue.json` `queue_as_of_date`, **not** the scoring cutoff. Never the
  system date.

## Change log

### 2026-12-04 (Codex — GitHub handoff)
- Replaced the legacy Apps Script files on GitHub main with the Python Web App.
- Documented a fresh local reviewer setup without sharing secrets, input batches,
  or run history. No pipeline logic changes.

### 2026-11-28 (Claude Code — Docker image)
- New `Dockerfile` (python:3.11-slim, `pip install -r requirements-postgres.txt`, non-root uid 1000, port 8000,
  `WPH_DATA_DIR=/app/data` volume) and `.dockerignore` (excludes `.env*`, `.secrets/`, credential JSON/keys, `data/`,
  `archive/`, venvs). Secrets are never baked in: run with `--env-file .env -v $PWD/data:/app/data`; Google ADC needs
  `-v ~/.config/gcloud:/home/wph/.config/gcloud:ro`. HTTP demo needs `-e WPH_SECURE_COOKIES=false`.
- Verified: image 1.39 GB, sklearn 1.6.1, no `.env`/`.secrets`/data inside; smoke run on an empty data dir →
  `/login` 200, `/api/dags` 401. No app code changes.

### 2026-11-27 (Claude Code — Model Health & Lifecycle Monitoring layout)
- UI only (`model-health.js/css?v=20261127-life1/-life3`, `observability.js` + `ml-observability.css?v=20261127-life1`):
  green Operational Health (Healthy only when every `active.validation` check passes AND model inputs are complete; else
  red "Attention needed" naming the failed checks) with RF V4 / Features / Validation tiles; Monitoring Overview rows
  (Feature Drift "Baseline required", Prediction Drift "Next monthly review", Model Performance "Collecting outcomes",
  Retraining "Pending evaluation"; neutral grey while pending, amber/red only for real signals); Outcome Tracking bar with
  the 80% target marker and Returned / Non-return / Pending tiles; collapsed "Monitoring Policy & Technical Details"
  (criteria, baselines, period, sample, outcome definition, the 8 validation pills).
- The separate "Feature and model health" section is no longer rendered when model-health.js is loaded (`mlHealthItems` /
  `mlHealthPills` reused inside the details; `mlHealth` kept as fallback). No backend, data or monitoring-logic change.
- Gotcha: `.ml-card svg { width: 100% }` stretched the row icons to the card width (page scrolled horizontally) → pinned
  with `.mh svg.mh-icon`.
- Tests `tests/model-health-ui.test.cjs` (5). Chrome on a COPY of the data dir (8014; 8013 was down) at 1440 and 820 px:
  values match the API (8/8, 238/138/747, 33.5%), details collapsed, no page horizontal scroll, no JS errors, GET only.
  Screenshots `docs/screenshots/model-lifecycle-*.png`. Backup `archive/backups/pre-lifecycle-ui-20261127T202633/`.

### 2026-11-27 (Claude Code — Model Health & Retraining Decision)
- Evidence checked first: the model artifact has no training distribution and no training data/code exists in the repo
  or `../Wellness_Sukhumvit_Tech_Handover 2` (only reports) → Feature Drift "Not evaluated". Target taken from the
  handover V3.1/V4 reports (not inferred); production eligibility/threshold code matches; the PostgreSQL qualifying-visit
  query reproduces the active snapshot's 25,451 qualifying visits exactly. CRM "returned" (any COMPLETED visit at the
  branch) is NOT the target and is not used.
- Real result (10 Nov snapshot, data through 27 Nov): Insufficient Evidence; prediction drift not evaluated (baseline
  09 Nov, same month); 376 / 1,123 outcomes resolved (238 returned, 138 crossed, 747 open) → Pending outcomes;
  80% guaranteed resolvable by 20 Feb 2027. Monthly scoring history unchanged.
- Files: new `app/model_health.py`, `app/static/model-health.js?v=20261127-mh1`, `model-health.css?v=20261127-mh2`;
  `ml_observability.evidence` adds `model_health` (errors degrade to Insufficient Evidence); `observability.js` +
  `ml-observability.css` → `?v=20261127-mh1`. Outcome computation is cached per snapshot + coverage + table hashes
  (first load ~3 s, then ~0.6 s). Restart the server (Python).
- Tests: `tests/test_model_health.py` (V3.1 labels incl. floor/equality/censoring, PSI, decision policy, baseline rules:
  hash-tampered / other model excluded, same month not evaluated, later month evaluated), `tests/model-health-ui.test.cjs`.
  All Python and UI tests pass. Chrome on a COPY of the data dir (8014, real Supabase read-only) at 1440 and 820 px: values
  match the API, no JS errors, no write requests, no page horizontal scroll. `scripts/verify_model_health_browser.mjs`;
  screenshots `docs/screenshots/model-health-*.png`. Backup `archive/backups/pre-model-health-20261127T184824/`.

### 2026-11-27 (Claude Code — Full Pipeline performance, options 1 + 3)
- Cause (real run, 229 s): the STG gate ran 5× per full pipeline at ~20 s each (36 files × 3 Drive calls), PostgreSQL
  re-downloaded STG (prepare ~38 s) and the commit re-canonicalised full tables ~7× (CPU, ~24 s).
- Changes: gate = one listing per zone + one request per file, still 3 workers and full checksums; PostgreSQL reuses
  the verified STG bytes; COPY bulk upsert; canonical reuse; batched catalog/money queries (see Key behaviours).
  Files: `app/storage.py`, `runner.py`, `postgres_dwh.py`, `postgres_daily.py`, `tasks/stg_to_dwh.py` (source_path URI
  from the verified listing). No UI, scoring, CRM logic, RBAC or validation-rule changes. Restart the server (Python).
- Benchmark `scripts/benchmark_full_pipeline.py` (setup/run/report): real Google Drive in a NEW isolated folder with
  copies of the real RAW 2026-11-26, local PostgreSQL loaded with a read-only copy of Supabase behind a proxy adding the
  measured 34 ms RTT (emulated), copied audit DB/CRM files; run under `caffeinate` (Mac sleep corrupts timings).
  Force: 213.8 → 133.6 s; Incremental: 190.1 → 102.9 s (median of 2 runs each). Drive list calls 610 → 200, Drive downloads
  245 → 234, DB statements 144 → 101. Warehouse content, STG content, CRM queue, upsert counts and 9 reconciliation
  reports identical before/after. Remaining floor: RAW validate+write ~50 s and 5 gates × ~13 s (Drive download latency).
- Tests: `tests/test_stg_gate_perf.py` (modified/missing STG, modified RAW, partial batch, change after queue blocked at
  execution, reuse without download, tampered reuse rejected, canonical reuse). `test_postgres_dwh.py` bypass retargeted.
  232 Python OK incl. 13 PostgreSQL integration tests (local), all UI tests pass. Real-Drive negative checks (isolated
  partition): modified / deleted / replaced / duplicated STG and modified RAW → PostgreSQL and CRM refused.
  Backup `archive/backups/pre-pipeline-perf-20261127T154455/`.

### 2026-11-26 (Claude Code — Resume check indicator + Task Details mode)
- Resume readiness was slow (measured 19.7 s on real Drive: 19.2 s reading 18 STG + 18 RAW files for checksums).
  `runner._audit_batch` factored out of `verify_stg_batch` (same results); `resume_plan` answers from the audit log
  without storage reads when a file's latest attempt already failed, otherwise runs the full checksum check;
  `stg_batch.storage_checked` / `check_ms` returned. UI `resume.js/css?v=20261126-resume4`: spinner, live elapsed
  seconds, plain explanation, "Checking…" disabled button, and "Checksums verified on storage in N s" / "Answered from
  the run history" after the check.
- Task Details (DAG inspector and Monitoring dialog, `app.js?v=20261126-taskmode1`): Load date and Processing mode above
  Source path, from the selected run (`runProcessingMode`: recorded mode; "Not recorded (run predates Processing Mode)";
  "Not applicable" for scoring) — never the date picker or current Settings.
- Tests: `tests/test_resume_pipeline.py` (no storage read when the audit already fails), `tests/resume-ui.test.cjs`,
  `tests/run-grid-ui.test.cjs`. Verified in Chrome on a COPY of the audit DB (8014): elapsed ticks 2 s → 3 s; all 6 DAGs
  show the fields in order; CRM shows recorded Force while current setting is Incremental. Screenshots
  `docs/screenshots/resume-checking.png`, `task-details-mode.png`; `scripts/verify_task_mode_browser.mjs`.
  Backup `archive/backups/pre-task-details-mode-20261126T235142/`.

### 2026-11-26 (Claude Code — Data Platform shell)
- `index.html`: Environment / Production moved from the sidebar to the header badges (`.env-badge`, first beside the
  title); sidebar bottom (`.side-bottom`) = divider → role profile (avatar, "Data Platform" / "Platform Team", same
  pattern as the portal sidebars) → Sign out. New `platform-shell.css?v=20261126-shell1` (after styles.css); collapsed
  sidebar (<1050 px) shows the avatar only. `tests/ui.test.cjs` sidebar test updated. UI only.
- Verified in Chrome on 8013 at 1440 and 1000 px (no page horizontal scroll); Sign out → /login and APIs return 401.
  `scripts/verify_platform_shell_browser.mjs`; screenshots `docs/screenshots/platform-shell-*.png`.
  Backup `archive/backups/pre-platform-shell-20261126T234103/`.

### 2026-11-26 (Claude Code — CRM historical reprocessing)
- Fixed "Cannot replace a newer CRM queue with older data" failing valid historical reruns (5 real failures for
  2026-11-25 after the queue reached 11-26, plus one Full Pipeline). Execution now succeeds and the result is kept as
  history; the active queue is only replaced by same/newer dates (see Key behaviours). Applies in both processing modes.
- Files: `tasks/crm_daily_ops.py` (`PUBLICATION`, `snapshot_for`, `save_history`, `run`), `runner.py` (metadata
  `crm_publication`, full-pipeline step message), `app.js?v=20261126-crmpub1` (`crmPublicationHtml`, Run History note),
  `run-grid.css?v=20261126-crmpub1`, runbook section, `scripts/e2e_resume_setup.py --raw-only`. Backup (incl. the real
  `queue.json`) `archive/backups/pre-crm-historical-20261126T232743/`.
- Tests: `tests/test_crm_historical.py` (newer/historical/same date × both modes, older-snapshot path, guard), UI test in
  `tests/run-grid-ui.test.cjs`. All Python and UI tests pass.
- Web UI on the isolated stack (3 load dates): Incremental and Force — historical CRM and Full Pipeline runs SUCCESS with
  "Not published — newer active queue preserved" and queue.json untouched; same date UNCHANGED (incremental) / PUBLISHED
  (force); newer dates PUBLISHED. 0 failed runs, 0 scoring runs, staff review and score snapshot unchanged.
  `scripts/verify_crm_historical_browser.mjs`; screenshots `docs/screenshots/crmpub-*.png`.

### 2026-11-26 (Claude Code — Task × Run history header)
- Replaced the rotated run labels with horizontal two-line headers ("26 Nov" / "22:23", Asia/Bangkok) via
  `runHeadingParts` / `runHeadingHtml` in `app.js?v=20261126-grid1`; tooltip = full timestamp, load date, run ID; the
  selected run's header is highlighted. New `run-grid.css?v=20261126-grid1` (loaded after styles.css): 72 px run
  columns, 220 px sticky task column, sticky header row, scrolling contained in `.matrix-scroll`. Applies to every DAG
  (one shared grid). UI only. Test `tests/run-grid-ui.test.cjs`; backup `archive/backups/pre-grid-header-20261126T231958/`.
- Verified in Chrome for all 6 DAG pages using a COPY of the audit DB (8013 was down and an orphaned RUNNING
  `wph_crm_daily_ops__2026-11-25__d484b123` exists; starting the app on the real data dir would mark it FAILED):
  transform none, 72 px columns aligned to status cells, header 43 px (was ~105 px), sticky task column, no page
  horizontal scroll, header click selects run, cell click selects task. `scripts/verify_run_grid_browser.mjs`.

### 2026-11-26 (Claude Code — Processing Mode for all 4 DAGs)
- Settings now covers `wph_full_pipeline`, `wph_raw_to_stg`, `wph_stg_to_postgres`, `wph_crm_daily_ops` (default scope:
  all four) with real execution behaviour for each (see Key behaviours). Full-pipeline children all inherit the mode.
  Files: `processing_mode.py`, `runner.py`, `postgres_daily.py`, `postgres_dwh.py`, `tasks/crm_daily_ops.py`,
  `settings.js?v=20261126-4dags2`, runbook table. Backup `archive/backups/pre-settings-4dags-20261126T230126/`.
- Tests: `tests/test_processing_mode.py` (+ merge_daily force incl. older-load guard, publish_queue force incl. window /
  newer-queue checks, capture for all 4 DAGs, children inherit). Full suite incl. the 13 PostgreSQL integration tests on
  a local disposable server: 218 OK, 0 skipped. UI tests all pass.
- Web UI on the isolated stack, each DAG twice on the same date: Incremental → RAW 18 SKIPPED, PostgreSQL 0 upserted,
  CRM SKIPPED; Force → RAW 18 SUCCESS (18 ignored), PostgreSQL 9 upserted each time, CRM republished; full pipeline Force →
  3 Force children; full-only scope → standalone PostgreSQL Incremental (0) but full children Force. Settings survived a
  server restart (checkboxes and chips restored). Warehouse 1 row/table, 9 reports PASSED, staff review preserved, score
  snapshot sha256 unchanged, 0 scoring runs, 25 runs 0 failed. `scripts/verify_processing_4dags_browser.mjs`;
  screenshots `docs/screenshots/4dags-*.png`.

### 2026-11-26 (Claude Code — Settings: Apply to DAGs)
- Replaced the static "Affected DAGs" with "Apply to DAGs" checkboxes + Select/Deselect all. Mode and scope saved
  together (one transaction) in `platform_setting`; API returns `apply_to_dags` and per-DAG `effective`; Run DAG chips
  show each DAG's effective mode. `runner._captured_mode(conn, orchestrator_id, dag_id)`. Files: `processing_mode.py`,
  `runner.py`, `main.py`, `settings.js/css?v=20261126-scope1`, runbook. Backup `archive/backups/pre-settings-scope-20261126T225456/`.
- Tests: scope cases in `tests/test_processing_mode.py` (full-only, raw-only, none, invalid DAG, persistence), UI
  `tests/settings-ui.test.cjs`. All Python and UI tests pass.
- Verified via the web UI on the isolated stack: Force→full only persisted after reload; standalone RAW Incremental
  (18 SKIPPED), full pipeline Force (child 18 SUCCESS, 18 checksum_match_ignored, PostgreSQL + CRM SUCCESS); Force→raw
  only: standalone 18 SUCCESS (Force), full pipeline child 18 SKIPPED (Incremental). Settings changed to Incremental
  while a full pipeline was RUNNING and before its child was created: child still FORCE (inherited).
  `scripts/verify_processing_scope_browser.mjs`, `scripts/verify_processing_mode_midrun.mjs`; screenshots `scope-*.png`.

### 2026-11-26 (Claude Code — Settings / Processing Mode)
- New sidebar **Settings** page (Pipeline Settings → Processing Mode: Incremental (default) / Force Reprocess, Affected
  DAGs, Save). Backend single source of truth `platform_setting` (`app/db.py`), `app/pipeline/processing_mode.py`,
  `GET|PUT /api/settings` (`app/main.py`; `updated_by` from the session). `runner.py`: `_captured_mode` writes
  `metadata.processing_mode` when RAW/full runs are queued (full-pipeline child inherits; resume records it with a note),
  `_validate_file(..., mode)` ignores the checksum-reuse shortcut under FORCE, `stg_batch.processing_mode` recorded.
- UI: mode chip beside Run DAG (RAW / full pipeline), "Processing mode for this run" line in run detail, Mode column in
  Run History (`settings.js?v=20261126-settings2`, `settings.css?v=20261126-settings1`, `app.js?v=20261126-settings1`).
  Fixed during browser test: a settings refresh could overwrite an unsaved selection.
- Tests: `tests/test_processing_mode.py` (incremental skip, force rewrite + logs, validation still fails bad files,
  selective retry, capture at queue time, child inheritance, RBAC 403), `tests/settings-ui.test.cjs`; `ui.test.cjs`
  sidebar now expects Settings, and its stale `styles.css` token was updated to `20261126-load-result` (all UI tests pass).
- Verified through the web UI on the isolated stack (local folders + local PostgreSQL): Incremental run1 18 SUCCESS,
  run2 18 SKIPPED; Force run 18 SUCCESS with 18 `checksum_match_ignored`; full pipeline under Force → child Force 18
  SUCCESS, PostgreSQL + CRM SUCCESS; back to Incremental → child 18 SKIPPED; warehouse 1 row/table (no duplicates);
  business/crm PUT → 403. `scripts/verify_processing_mode_browser.mjs`; screenshots `docs/screenshots/mode-*.png`.
  Backup: `archive/backups/pre-settings-20261126T224014/`.

### 2026-11-26 (Claude Code — Kanban drag & drop)
- CRM Kanban cards are draggable (`portal.js?v=20261126-dnd1`, styles in `pet-overview.css?v=20261126-dnd1`). While
  dragging, each lane shows one drop zone per review status (Closed → "Reviewed" / "No action"; current status dimmed).
  A drop PUTs `/api/crm/reviews/{pet}` with `{status, note: existing note, run_id}` — same API/validation as Update
  status; same-status drop is a no-op; errors leave the board unchanged. The status dropdown remains the keyboard /
  touch alternative. No backend change.
- Verified in Chrome on 8013 with real data, PUT intercepted (no real review changed): Pending → Investigating
  (lanes 298/0/1 → 297/1/1) → No action; `scripts/verify_kanban_dnd_browser.mjs`; screenshots
  `docs/screenshots/kanban-*.png`; test in `tests/pet-overview-ui.test.cjs`.

### 2026-11-26 (Claude Code — CRM Pet Overview)
- Redesigned the CRM Pet Overview (`crmPetOverview` in `portal.js?v=20261126-pet2`, new `pet-overview.css?v=20261126-pet1`):
  Pet ID + priority badge, pet name + age at prediction (score cutoff − birth date), readable prediction date,
  2×2 KPIs, Review status + "Update status" directly under the KPIs (same review form via `form="review-<id>"`;
  status values, notes and save unchanged), lavender "AI-Assisted Personalized Retention Offer" card whose title and
  sentence are the snapshot's rule-based `recommended_review_action` (display split only), labelled "not generated
  live by AI · staff review required"; rationale / recent services (`service_history_latest_5…` from the snapshot) /
  "No verified promotion available" in a collapsible section. Visit history and priority disclosures kept.
- `/api/crm` (`app/portal.py`): adds `recommended_review_action`, `service_history_latest_5_catalog_items_asof_anchor`
  (when present in the snapshot) and `pet_name`/`birth_date` from `dim_pet` via `pet_profiles()` (read-only; on any
  PostgreSQL error returns none and `pet_profiles_available: false`, UI shows "not available"). No scoring changes.
- Verified in Chrome (8014, real data, 396/396 pets named) for one real pet per P1–P4: name, age, date, KPIs, badge and
  recommendation match `/api/crm`; Update status sent `{status, note, run_id}` (PUT intercepted in the browser, real
  reviews untouched). `scripts/verify_pet_overview_browser.mjs`; screenshots `docs/screenshots/pet-overview-P*.png`;
  test `tests/pet-overview-ui.test.cjs`. Backup: `archive/backups/pre-pet-overview-20261126T222619/`.
- User saw "not available" on 8013 (server started 22:22, before the API change at 22:26). `portal.js?v=…pet3` now
  shows "not loaded · restart server" when `pet_profiles_available` is absent from the response.

### 2026-11-26 (Claude Code — Resume Pipeline)
- Fixed: after a successful child RAW → STG retry, the failed `wph_full_pipeline` stayed FAILED with downstream
  BLOCKED and no way to continue except a brand-new run. Added Resume Pipeline (see Key behaviours). Failed runs and
  their tasks are never modified; lineage is derived (`resumed_by` on full-pipeline run payloads).
- Files: `app/pipeline/runner.py` (`_full_pipeline_start_guards` factored out of `_queue_run`, unchanged rules;
  `resume_plan`, `resume_full_pipeline`, `_reuse_stage`, plan-aware `_execute_full_pipeline`), `app/main.py`
  (2 endpoints), new `app/static/resume.js`/`resume.css` (`?v=20261126-resume2`/`-resume1`), `app.js` hook
  (`?v=20261126-resume1`), `docs/runbook.md`. Tests: `tests/test_resume_pipeline.py` (real RAW → STG on local zones),
  `tests/resume-ui.test.cjs`.
- E2E through the real web UI on an isolated stack (local folders + disposable local PostgreSQL on 127.0.0.1:55439,
  fresh audit DB, synthetic CRM snapshot fixture; no Drive/Supabase): full run FAILED (visits.csv missing) → child
  "Retry 1 failed" SUCCESS → parent panel 18/18 Ready → Resume → RAW reused, PostgreSQL + CRM Daily Ops SUCCESS;
  1 row per table, reports PASSED, queue published, 0 scoring runs, original FAILED preserved, second resume 422.
  Fixed during E2E: the recovery panel cached its status per run; now it re-checks per page view.
  Screenshots `docs/screenshots/resume-*.png`. Backup: `archive/backups/pre-resume-pipeline-20261126T215833/`.
- User hit "Recovery status unavailable: Not Found" on 8013: server started 20:54, before the resume API (21:59).
  `resume.js?v=20261126-resume3` now says to restart the server on a 404.

### 2026-11-26 (Claude Code — login page redesign)
- `/login` (`FORM`, `ROLE_ICONS`, `_role_card`, `DEMO_SELECTOR` in `app/portal.py`): white card on soft teal
  background, paw brand, role cards with outline icons + radio indicators (selected = teal border/tint via
  `aria-pressed`), Data Platform text now "DAGs · Monitoring · ML Observability" (SQL Explorer removed), OPS/CRM →
  "CRM Operations Dashboard", field icons, show/hide password (`login-form.js`, always loaded), full-width teal
  submit. New `login.css?v=20261126-login1`; `portal.css` is no longer referenced. `login.js` now focuses
  `button[type="submit"]` (the toggle is also a button). Errors render in `.login-alert` (hidden when empty).
  `FORM` goes through `str.format`: no literal braces. Auth, RBAC, sessions, redirects and autofill unchanged.
- Verified in Chrome (8014 with new code): no scroll at 1440×900, 1280×720, 390×844; toggle; invalid-login error;
  real sign-in for platform → `/`, business → `/management`, crm → `/crm`, each denied other roles' APIs (403).
  `scripts/verify_login_browser.mjs <dir> [port]`; screenshots `docs/screenshots/login-*.png`; tests in
  `tests/login-ui.test.cjs`. Backup: `archive/backups/pre-login-redesign-20261126T203521/`.

### 2026-11-26 (Claude Code — favicons)
- Paw favicons reusing the portal sidebar paw (Lucide paw-print): teal `#0f9187` for Data Operations (`index.html`)
  and the login page (`FORM` in `app/portal.py`, teal-themed), purple `#6d28d9` for Management / CRM
  (`portal.html`). Each page links SVG + 32 px PNG (Safari fallback) + 180 px `apple-touch-icon`, all `?v=paw1`
  (`app/static/favicon-{ops,portal}.svg`, `favicon-{ops,portal}-32.png`, `apple-touch-icon-{ops,portal}.png`;
  PNGs rendered from the SVGs with Chrome). Bump `?v=` if the icons change. UI only.
- Verified in headed Chrome (off-screen, port 8014 with new code): every icon loads, and Chrome's tab icon
  (`/json/list` `faviconUrl`) is the paw on /login, /, /management, /crm (`scripts/verify_favicon_browser.mjs
  <dir> [port]`; headless Chrome reports no tab icon). Safari not automated (remote automation not enabled).
  Test `tests/favicon-ui.test.cjs`. Backup: `archive/backups/pre-favicon-20261126T202224/`.

### 2026-11-26 (Claude Code — Data as of)
- Fixed the header indicator: CRM showed the model score cutoff (10 Nov) instead of queue coverage (25 Nov);
  Management used max visit date instead of the verified DWH coverage. Added read-only `data_as_of` to
  `/api/management` (`app/management.py`); `portal.js?v=20261126-asof1` formats both from API metadata.
  Scores, scoring metadata (branch bar / help lines), reviews and design unchanged.
- Tests: `tests/test_management_coverage.py`, new case in `tests/assistant-ui.test.cjs`. Verified in Chrome
  after the successful Full Pipeline for 2026-11-25 (server instance on 8014 with new code): both show
  "Data as of: 25 Nov 2026", one indicator each, matching API; Management latest visit = 2026-11-25, CRM returns
  within (cutoff, queue date]. `scripts/verify_data_as_of_browser.mjs <dir> <business|crm> [port]`; screenshots
  `docs/screenshots/data-as-of-*.png`. Backup: `archive/backups/pre-data-as-of-20261126T201600/`.

### 2026-11-26 (Claude Code — Management / OPS-CRM sidebar)
- One shared sidebar in `portal.html` + new `portal-sidebar.css?v=20261126-side1` (248 px, overrides old `.side`
  rules in `dashboard.css`): paw logo + "WELLNESS PET", subtitle (Business Analytics / CRM Operations), WORKSPACE
  nav with outline icons (no emoji), light-purple active item, role indicator (Management · Business Team /
  OPS / CRM · OPS/CRM Team), Sign out with logout icon. Removed the "Analytics guardrails" box and footer text;
  `crm()` no longer overwrites the sidebar label with the branch (branch stays in the branch bar).
- Guardrail text moved into the dashboards: Management → "Management Decision" help line; CRM → Pet Queue
  intro. Labels set in `portal.js?v=20261126-side1`. No RBAC, API, metrics or assistant changes.
- Tests: `tests/assistant-ui.test.cjs` (new sidebar test, portal.js version). Verified in headless Chrome on 8013
  for both roles (identical geometry, 1440 and 800 px): `scripts/verify_portal_sidebar_browser.mjs <dir> <business|crm> [width]`;
  screenshots `docs/screenshots/portal-sidebar-*.png`. Backup: `archive/backups/pre-portal-sidebar-20261126T200728/`.

### 2026-11-26 (Claude Code — SLA summary table)
- Replaced the SLA timeline chart with compact summary cards and a summary table; source-file details kept.
  UI only (`sla.js`, `sla.css`, `tests/sla-ui.test.cjs`; assets `sla.js?v=20261126-sla5`, `sla.css?v=20261126-sla6`).
  No changes to `app/sla.py`, the API or `sla_observation`. Backup: `archive/backups/pre-sla-table-20261126T174649/`.
- Verified in headless Chrome on port 8013 for load dates 2026-11-25 (all Recorded) and 2026-11-12 (Source
  Delivery Observed); screenshots `docs/screenshots/sla-summary-*.png`; script `scripts/verify_sla_browser.mjs
  <out.png> [load_date]` (needs Chrome on CDP port 9333).
- Pre-existing failure not caused by this change: `tests/ui.test.cjs` expects `styles.css?v=20261126-retry-sla`,
  but `index.html` now has `20261126-load-result` (Codex bump). Update the test's version token.

### 2026-11-26 (Codex — Execution Result)
- Split Task Details into bulleted Load Conditions and a separate Execution Result with the recorded status,
  reason, counts and validation events. Committed PostgreSQL attempts explicitly show zero upserts when recorded.
- Cache-busted JS/CSS; verified all three DAG inspectors in Chrome using existing runs, including RAW failure,
  blocked and skipped states and PostgreSQL success with zero upserts. UI only.

### 2026-11-26 (Codex — Task Details)
- Replaced the visible checksum with DAG-specific Load Condition rules and recorded task outcomes for RAW → STG,
  STG → PostgreSQL, and CRM Daily Ops in both task details views. Existing checksums remain in Logs.
- Bumped the `app.js` asset version. Verified all three DAG inspectors in Chrome against existing run history
  on port 8013. No pipeline, API, schema, or run-history changes.

### 2026-11-26 (Codex)
- RAW → STG: changed validation failure handling to allow independent writes, with three workers and a strict
  18-file readiness gate before PostgreSQL and CRM Daily Ops. Reuse requires matching RAW checksum and verified STG.
- Recovery: verified in the local run log that the missing-`visits.csv` run under the new code recorded 17 SUCCESS
  and 1 FAILED. A retry from a legacy run rechecked its 17 BLOCKED files (all SKIPPED) and loaded only `visits.csv`.
  To continue downstream after child recovery, use **Resume pipeline** on the failed parent run (added later).
- Updated the current-behaviour notes above; this documentation edit did not change pipeline code or run history.

### 2026-11-25 – 2026-11-26 (Claude Code session)
- RAW → STG parallel execution, validation barrier, transient-only I/O retry, retry guard for changed inputs,
  STG batch gate for PostgreSQL/CRM Daily Ops; Drive client made thread-safe. Benchmark:
  `scripts/benchmark_raw_to_stg_drive.py` (real Drive, 1 vs 3 workers: 98.1 s → 35.4 s, outputs identical).
- Scoring: `score_month` added to manifests; snapshot-history tests. Backup of CRM state before scoring in
  `archive/backups/pre-scoring-*`.
- ML Observability page (`app/ml_observability.py`, `/api/ml-observability`): Sukhumvit-only KPIs, historical
  holdout metrics (from `models/model_comparison.csv`, verified against the model artifact), P1–P4 / risk charts,
  health checks, monthly history; technical evidence collapsed. Pipeline data quality moved to Monitoring.
- UI: sidebar redesign (220 px, Lucide icons, SQL Explorer removed from nav only); DAG table "Schedule" →
  "Frequency" (Monthly for scoring, Daily otherwise; display only).
- Management/CRM AI launcher: white 56 px circle with sparkles; popup is a predefined Q&A ("Quick Insights", no
  LLM, answers computed from loaded dashboard data and active filters); fixed 360×580 popup, only history scrolls.
- Retry UX: button shows "Retry N failed · re-check M blocked"; "Checking (unchanged)" cell state; RAW retry
  summary (Reprocessed / Unchanged / Failed / Blocked).
- SLA Monitoring added to Monitoring (cards, timeline — since replaced by a summary table, 18-file table). New table `sla_observation`.
- Docs: `docs/runbook.md` (RAW → STG, SLA), `docs/demo-portal.md`; screenshots in `docs/screenshots/`.

## Open items

- `wph_crm_daily_ops__2026-11-25__d484b123` is recorded RUNNING but no server is running (server stopped mid-run,
  2026-11-26 23:19). The next app start marks it FAILED ("Interrupted by application restart"); rerun CRM Daily Ops then.

- Google Drive auth is gcloud ADC (`WPH_GOOGLE_AUTH_MODE=adc`). `invalid_grant: Token has been expired or revoked`
  = the ADC refresh token expired (last consent 2026-11-19; Testing-mode OAuth apps expire tokens after 7 days).
  Fix: the user runs `bash connect_drive.sh` (browser consent; agents cannot do this), then restarts the server.

- Restart the user's server on 8013 after Python changes (no reload; `WPH_RELOAD=1 ./run.sh` enables it but
  interrupts running pipeline runs). Latest pending: resume audit pre-check (2026-11-26 23:55).

- The user's server on port 8013 must be restarted to serve `/api/sla` (started before that code existed).
- `test_raw_to_stg_parallel` takes ~23 s after another session changed `runner.py`/`raw_to_stg.py`
  (2026-11-26 10:31); tests pass. Investigate only if asked.
- `dashboard/` (Streamlit) has not been re-verified recently.
- `scripts/check.sh` uses `.venv`; update it to `.venv-platform` if the user agrees.
