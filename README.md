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

## Current demo pipeline

`wph_full_pipeline` runs **RAW → STG → PostgreSQL → CRM Daily Ops** for one selected load date:

1. `wph_raw_to_stg` validates the 18 daily CSV files and writes valid files independently to STG. Downstream waits until all 18 are verified.
2. `wph_stg_to_postgres` loads six dimensions and three facts into Supabase PostgreSQL (`dbt_core`), using keyed upserts and an atomic commit.
3. `wph_crm_daily_ops` refreshes the CRM queue using verified warehouse data and a scoring snapshot. `wph_pet_model_score` is triggered separately; the full pipeline does not run it.

SQLite stores local run history in `data/operations.db`. SQLite warehouse mode is an offline option, not the warehouse used by the configured demo.

## Documentation

- [Architecture](docs/architecture.md) — components, data flow, and role boundaries.
- [Pipeline runbook](docs/runbook.md) — live setup, validation, Retry, Resume, monitoring, and tests.
- [Demo guide](docs/demo-portal.md) — UI review versus the configured end-to-end demo.
- [PostgreSQL migration](docs/postgres-migration.md) — optional guide for an existing SQLite warehouse.

The repository includes a Dockerfile, but the quick start does not require Docker. Keep runtime data, credentials and tokens outside Git.
