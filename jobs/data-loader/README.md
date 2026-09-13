# Data loader

Reserved for the Cloud Run Job that imports CSV or Excel files.

Processing contract:

1. Read an immutable source file from the Cloud Storage `landing` prefix.
2. Validate file metadata, headers, data types, and required business keys.
3. Normalize and stage rows without modifying operational tables.
4. Deduplicate and load all accepted rows in a database transaction.
5. Write an audit summary and move the source to `accepted` or `rejected`.

The loader must be idempotent. A source checksum or import batch ID must prevent
the same file from being applied twice.

## Daily source selection

The job resolves the source path automatically as T-1 in the business timezone:

```text
raw/wellness_pet/load_date=YYYY-MM-DD/customers.csv
```

Environment variables:

- `GCS_BUCKET` is required.
- `SOURCE_PREFIX` defaults to `raw/wellness_pet`.
- `ENTITY` defaults to `customers`.
- `BUSINESS_TIMEZONE` defaults to `Asia/Bangkok`.
- `LOAD_DATE` is optional. When omitted, the job uses T-1. Set
  `LOAD_DATE=YYYY-MM-DD` only for a backfill or manual rerun.
