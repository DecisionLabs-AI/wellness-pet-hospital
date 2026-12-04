# Application architecture

The current demo uses FastAPI for the UI and API, Google Drive for RAW and STG, and Supabase PostgreSQL (`dbt_core`) for the analytical warehouse. SQLite `data/operations.db` stores local run, task and event history; it is not the active analytical warehouse. The SQLite warehouse path remains available as a separate legacy/local option.

```text
Google Drive RAW (18 CSVs per load date)
  → wph_raw_to_stg → Google Drive STG
  → wph_stg_to_postgres → PostgreSQL (6 dimensions + 3 facts)
  → wph_crm_daily_ops → CRM queue

wph_pet_model_score: separate manual scoring job → verified scoring snapshot
```

`wph_full_pipeline` runs the three operational DAGs in order for one load date. It does not run model scoring or install a scheduler.

| Layer | Implementation |
|---|---|
| RAW → STG | Up to three concurrent workers. Validate each file and write valid files independently. Reuse unchanged input only when the existing STG output verifies. An invalid file does not overwrite valid STG. |
| Downstream gate | PostgreSQL and CRM Daily Ops require all 18 STG files for the load date to verify. Partial STG results do not qualify. |
| PostgreSQL | Incremental keyed upserts, with unchanged/older-record handling. The full nine-table load commits atomically and verifies keys, row counts and monetary totals. |
| CRM | Manually score with the frozen Random Forest V4 for Sukhumvit. Daily Ops uses verified DWH coverage and a matching scoring snapshot, updates the follow-up queue, and does not change risk scores, original priorities or staff reviews. |
| Operations | Data Platform can inspect DAGs, task outcomes, logs, SLA observations and recovery. Retry creates a new attempt; Resume creates a linked full-pipeline run. |
| Business and CRM | Management sees aggregate business metrics; OPS/CRM sees the review queue. The backend enforces role access. |

For an offline review, follow the [Reviewer quick start](../README.md#reviewer-quick-start-local-no-cloud-credentials). It opens the app without cloud credentials but does not include input batches or a warehouse. For a live run, see the [runbook](runbook.md) and [demo guide](demo-portal.md).
