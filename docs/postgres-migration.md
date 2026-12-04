# Parallel PostgreSQL DWH migration

This is a migration and rollback guide for an existing SQLite warehouse, not a reviewer setup step. The current app defaults to PostgreSQL (`WPH_DWH_DESTINATION=postgres`, schema `dbt_core`). Use SQLite explicitly while rehearsing a migration. Startup does not migrate data or trigger the pipeline.

## What changes

- Manual `wph_stg_to_postgres` DAG: same STG contracts, six Dimensions and three
  Facts in `dbt_core`. All selected tables commit in one PostgreSQL transaction.
- Dimensions retain Type 1 keyed upsert. Historical Facts retain the current
  merge-by-business-key contract. The normal PostgreSQL DAG now reads **only the
  selected STG partition**, caches its files within that run, and never deletes
  target keys absent from that daily file. This is not CDC or an automatic watermark.
  File-level deletions need a separate explicit correction workflow. Full historical
  rebuild/migration remains a separate command, not the normal Run DAG action.
  Older master observations do not overwrite newer attributes. Migrated master
  rows without per-key provenance conservatively use the verified table cutoff.
  Logs count daily upserts separately from cumulative warehouse rows; whole-target
  key/content/money verification still runs before commit.
- Current payment grain is deliberately unchanged: `fct_payments.invoice_id`.
  Changing to payment_id is a separate business/schema migration, not hidden
  inside this database-engine move.
- Schema checks, deferred foreign keys, exact NUMERIC / integer cents,
  key/content/count/money readback and an advisory writer lock gate commit.
- A failed preparation, relationship check or readback rolls back the selected
  batch. Retry selects failed tasks; any unselected prerequisite must already
  exist in the target. A corrected dimension referenced by facts may require
  selecting the corresponding fact tables too.
- SQLite audit logs remain in `data/operations.db`; only the analytical DWH
  moves. SQLite fallback data and verified backfills are not modified.

## Safe sequence

1. Run `./run.sh` (Python 3.11). It installs requirements-postgres.txt in a separate
   `.venv-platform`, preserving the previous virtual environment.
2. Review the source without any PostgreSQL connection:
   ```sh
   .venv-platform/bin/python -m app.pipeline.postgres_migration plan --sqlite data/warehouse.db
   .venv-platform/bin/python -m app.pipeline.postgres_migration ddl
   ```
   The planner uses a read-only SQLite backup and validates all nine source
   reports, content hashes, counts, money and common source-date coverage.
   If it fails, correct/complete the existing source load first; do not bypass it.
3. Confirm the exact Supabase Project. Store its **PostgreSQL connection string**
   as WPH_POSTGRES_DSN in the server's ignored .env. This is not an API service-role
   key. Require TLS for remote connections. Keep WPH_DWH_DESTINATION=sqlite.
4. Create a dedicated non-admin SQL Explorer login in that project. Set
   WPH_POSTGRES_READER_DSN server-side. Grant schema USAGE and SELECT on just
   the nine tables, not _warehouse_state or other schemas. The Explorer refuses
   writer/admin credentials even inside a read-only transaction.
5. On the confirmed project only, explicitly initialize/migrate:
   ```sh
   .venv-platform/bin/python -m app.pipeline.postgres_migration migrate --sqlite data/warehouse.db --apply-schema
   .venv-platform/bin/python -m app.pipeline.postgres_migration compare --sqlite data/warehouse.db
   ```
   Existing untracked target rows or incompatible columns/keys/FKs stop migration.
   The command does not drop/recreate existing target tables or source files.
6. Run `wph_stg_to_postgres` on one test date from the Web App. Verify logs,
   counts, relationships, financial totals, retry and SQL Explorer queries.
7. Only after parity passes, set WPH_DWH_DESTINATION=postgres and restart the app.
   Monitoring then reads PostgreSQL coverage; CRM uses that selected source.
   The SQLite DAG refuses to silently load PostgreSQL.
8. Run `wph_pet_model_score` for the scoring cutoff, then `wph_crm_daily_ops` for the queue date.

## Frozen model compatibility

The approved DS package uses SQLite SQL. For PostgreSQL, the CRM DAG reads all
nine tables in one READ ONLY / REPEATABLE READ transaction, verifies the stored
content/count/money controls, and creates a **new immutable run-local SQLite
compatibility extract**. Features/inference use this extract; PostgreSQL remains
the DWH. No live SQLite warehouse is overwritten and no extract is published as
the PostgreSQL database. The frozen model and eligibility thresholds are unchanged.

## SQL Explorer and security

Select **DWH — PostgreSQL (parallel)**. It uses a separate SELECT-only login,
READ ONLY transaction, SELECT AST allowlist, statement timeout and row/response
limits. Existing SQLite and RAW/STG previews remain separate. Never put a DSN,
password or service-role key in HTML, screenshot, Git, query examples or slides.
The local demo Web App has no new multi-user authentication: do not expose its
run controls publicly merely because the database is hosted.

## Rollback and evidence

Set WPH_DWH_DESTINATION=sqlite and restart to use the unchanged local DWH.
If PostgreSQL has newer loads, SQLite will be older: compare coverage before
presenting it. Rollback does not copy PostgreSQL changes back into SQLite.
Do not delete target data to roll back.

Unit/UI tests use synthetic fixtures. PostgreSQL integration tests refuse remote
hosts and create/drop only randomly named test schemas in a disposable local DB:
```sh
WPH_TEST_POSTGRES_DSN='postgresql://TEST_ROLE@127.0.0.1:TEST_PORT/postgres' \
  .venv-platform/bin/python -m unittest discover -s tests -p test_postgres_dwh.py -v
node --test tests/ui.test.cjs tests/sql-explorer-ui.test.cjs
```
Supabase connectivity, actual-project grants, full-history migration performance
and Cloud cutover still require testing on the chosen target; local tests do not
prove those external conditions.
