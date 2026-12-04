# Wellness Pet Hospital · Demo launch

## Inspect the UI without cloud credentials

Use the [Reviewer quick start](../README.md#reviewer-quick-start-local-no-cloud-credentials). This opens the local UI and DAG definitions; it does not provide a populated warehouse or a runnable cloud pipeline.

## Run the configured demo

Run these commands from the existing application directory with the Python 3.11 platform environment:

1. The configured local demo credentials are in the private `.secrets/demo-login.json`
   file. Never share, commit or screenshot it. For a fresh setup, run
   `.venv-platform/bin/python -m scripts.portal_credentials`, choose three different
   passwords and copy the generated settings to the private `.env`.
2. Set `WPH_DWH_DESTINATION=postgres` and `WPH_POSTGRES_SCHEMA=dbt_core`.
   For the **local HTTP** demo only, run `WPH_SECURE_COOKIES=false bash run.sh`.
   Keep secure cookies enabled over HTTPS.
3. Open `http://127.0.0.1:8000/login`. The users are `platform`, `business`, and `crm`.
   Each lands in its own view. On the platform page, SQL Explorer's DWH option requires
   a dedicated SELECT-only `WPH_POSTGRES_READER_DSN`; it will reject an admin DSN.
   On the demo Supabase project the reader has a role-specific SELECT policy on each
   of the nine DWH tables; RLS stays enabled. If re-provisioning, confirm actual row
   counts, since a successful connection without an RLS policy can return zero rows.
4. In Data Platform, trigger RAW → STG and STG → PostgreSQL for **one** selected date.
   Confirm reconciliation in the run log. Trigger `wph_pet_model_score` manually for the chosen monthly cutoff, then `wph_crm_daily_ops` for the desired queue date.
   The existing frozen model publishes a verified pet score snapshot. Sign out before
   testing Business or OPS/CRM (or open separate browser profiles).

Use a load date with a complete RAW partition, verified warehouse coverage and a compatible scoring snapshot. Execution time varies with the batch and external services. A same-date
replay with identical business rows should commit zero new upserts.
ML Observability shows the frozen Random Forest V4 (Sukhumvit): the verified active snapshot,
re-derived validation checks, saved historical holdout metrics (kept separate from current
scoring) and every preserved monthly snapshot. Below it, the existing data-quality section
compares only full, reconciled RAW runs across distinct load dates;
the data-age display is not a scheduler SLA.

Management reads fixed aggregate queries from Supabase. CRM consumes only the
hash-verified scoring artifacts published from a PostgreSQL snapshot. Its local
SQLite compatibility extract is an input to the frozen model, not the live DWH.
Reviews are local operational state; saving a review does not send a message.
No scheduler runs as part of this demo.

### Sukhumvit CRM workflow

- Manually score with the frozen Random Forest V4; do not retrain. The scoring cutoff is inclusive. Verification precedes the atomic update of `crm/latest.json`; unchanged reruns keep the same published snapshot ID.
- Daily Ops reads the latest verified PostgreSQL score snapshot and complete warehouse coverage from the cutoff through the selected date. Only completed visits at Sukhumvit strictly after the cutoff count as returns. The separate queue file is bound to the score snapshot ID. A new score needs a new queue refresh. Neither run edits Staff Review records.
- Full Pipeline runs RAW → STG → PostgreSQL → CRM Daily Ops; it never triggers scoring. No scheduler is installed. Previous scoring artifacts and historical DAG run records remain available.
- Management receives aggregate counts and observed historical value only. CRM exposes the active and returned cohorts plus a scored-history view. The score cutoff, scoring time, queue coverage date and queue update time have different meanings.
- Historical scoring uses event dates; the current warehouse is not bitemporal. A backdated correction can change a regenerated score for a past cutoff.

