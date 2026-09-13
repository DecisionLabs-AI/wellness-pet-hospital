# Raw-to-Core data job

This Cloud Run Job validates the daily Raw-zone mock data and writes typed
Parquet files to the Core zone. Business data is not loaded into BigQuery at
this stage; BigQuery is used only for pipeline control metadata.

Processing contract:

1. Resolve the business date as T-1, unless a backfill date is supplied.
2. Read all 18 CSV entities from Cloud Storage Raw.
3. Validate Source Contract V1 headers, required fields, data types, lengths,
   and duplicate primary keys within each file.
4. Route invalid records to Cloud Storage quarantine.
5. Add batch, source-generation, processing-time, and schema-version metadata.
6. Write valid typed records to Cloud Storage Core as Snappy Parquet.
7. Record source, Core, and quarantine counts in BigQuery control metadata.

The loader is idempotent by pipeline stage, entity, source object path, and GCS
generation. Overwriting a Raw file creates a new generation and is treated as a
new source version.

An accepted source is skipped only while its expected Core Parquet object still
exists. If a Core object is accidentally deleted, the next run repairs that
entity from the same immutable Raw generation and records a new execution log;
no control-log deletion or forced stage name is required.

## Daily source selection

The job resolves the source and Core paths automatically as T-1 in the business
timezone:

```text
raw/wellness_pet/load_date=YYYY-MM-DD/customers.csv
core/wellness_pet/load_date=YYYY-MM-DD/customers.parquet
```

Environment variables:

- `GCS_BUCKET` is required.
- `SOURCE_PREFIX` defaults to `raw/wellness_pet`.
- `CORE_PREFIX` defaults to `core/wellness_pet`.
- `ENTITIES` defaults to all JSON contracts in `schemas/`. Use a comma-separated
  subset or `all`. The old `ENTITY` variable remains as a temporary single-entity
  compatibility override when `ENTITIES` is absent.
- `BUSINESS_TIMEZONE` defaults to `Asia/Bangkok`.
- `LOAD_DATE` is optional. When omitted, the job uses T-1. Set
  `LOAD_DATE=YYYY-MM-DD` only for a backfill or manual rerun.
- `PIPELINE_STAGE` defaults to `raw_to_core_v1` and forms part of the deterministic
  batch identity. This prevents an older BigQuery-loading stage from suppressing
  the Raw-to-Core run for the same GCS generation.
- `JOB_NAME` defaults to `wph-raw-to-core-v1`. Keep a distinct name for each
  deployed job so operational logs remain easy to identify.

## Source Contract V1

The 18 JSON files in `schemas/` intentionally match the original mock-data CSV
headers. They do not yet include the later ER additions for the person bringing
the pet, invoice recipient, or actual payer. Those additions belong in a future
Source Contract V2 after new mock data is generated.
