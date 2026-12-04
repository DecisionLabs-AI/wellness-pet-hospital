"""One STG date, atomic keyed upsert. Never prune other days or absent source keys.

Full source-file deletions are deliberately NOT inferred as database deletes.
They require a separate, explicit correction workflow. Existing migration master
rows use their verified cutoff as a conservative freshness floor until a newer
per-key observation is recorded. No source files or SQLite DWH are written.
"""
import json
from decimal import Decimal

from .postgres_dwh import connect, contracts, content_hash, canonical_rows, convert, q, PostgresWarehouseError
from .registry import MART_TASKS
from .sqlite_dwh import MONEY
from .tasks import stg_to_dwh as loader


def merge_daily(table, existing, incoming, previous, key_dates, day, *, force=False):
    keys = contracts()[table]["primary_key"]
    def identity(row):
        return json.dumps([str(row[k]) for k in keys], separators=(",", ":"))
    current = {identity(row): row for row in canonical_rows(table, existing)}
    accepted, ignored = [], 0
    key_dates = dict(key_dates)
    for row in canonical_rows(table, incoming):
        key = identity(row)
        old = current.get(key)
        if old and table.startswith("fct_"):
            immutable = {"fct_visits": ("pet_key", "visit_date_key"),
                         "fct_invoice_lines": ("invoice_id", "pet_key", "invoice_date_key"),
                         "fct_payments": ("payment_date_key",)}[table]
            if any(old[field] != row[field] for field in immutable):
                raise ValueError(f"Transaction key collision: {table}; correct source identity before retry")
        floor = key_dates.get(key, previous.get("as_of_date", ""))
        if old and table.startswith("dim_") and day < floor:
            ignored += 1
            continue
        if old and table.startswith("fct_") and key in key_dates and day < floor:
            ignored += 1
            continue
        if old and table == "dim_pet":
            for field, select in (("first_visit_date", min), ("last_visit_date", max)):
                values = [v for v in (old[field], row[field]) if v]
                row[field] = select(values) if values else ""
        if table == "dim_pet":
            cutoff = max(day, previous.get("as_of_date", day))
            row["age_range"] = loader._age_range(row["birth_date"], cutoff) or ""
        # Track the observed source date without rewriting unchanged business data.
        # Fact builders generate loaded_at per run, so it is not a correction.
        key_dates[key] = day
        # Incremental: an identical stored row is left alone. Force Reprocess re-upserts it (same content, by key);
        # the older-load guard above still applies, so forcing never overwrites newer data.
        if old and not force and all(old[field] == value for field, value in row.items() if field != "loaded_at"):
            continue
        current[key] = row
        accepted.append(row)
    return list(current.values()), accepted, key_dates, ignored


def bulk_upsert(conn, target, table, fields, keys, records):
    """Keyed upsert of all records in three statements (COPY into a transaction-scoped staging table, then one
    INSERT ... ON CONFLICT DO UPDATE). Same rows, keys and conflict rule as the former per-row executemany; it
    runs inside the caller's transaction, so the 9-table batch still commits or rolls back together."""
    if not records:
        return
    staging = q(f"_bulk_{table}")
    columns = ",".join(map(q, fields))
    conn.execute(f"CREATE TEMP TABLE {staging} ON COMMIT DROP AS SELECT {columns} FROM {target} WITH NO DATA")
    with conn.cursor() as cursor:
        with cursor.copy(f"COPY {staging} ({columns}) FROM STDIN") as copy:
            for record in records:
                copy.write_row(record)
    updates = ",".join(f"{q(name)}=EXCLUDED.{q(name)}" for name in fields if name not in keys)
    conn.execute(f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {staging} "
                 f"ON CONFLICT ({','.join(map(q, keys))}) DO UPDATE SET {updates}")
    conn.execute(f"DROP TABLE {staging}")


def publish_daily(warehouse, proposals, run_id, baseline, *, force=False):
    reports = {}
    with connect() as conn:
        conn.execute("SET LOCAL statement_timeout='10min'")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("wph:" + warehouse.schema,))
        warehouse.validate_schema(conn)
        prior = warehouse.reports(conn)
        if baseline is not None and prior != baseline:
            raise PostgresWarehouseError("PostgreSQL changed during preparation; retry from a fresh snapshot")
        for table in MART_TASKS:
            if table not in proposals:
                continue
            proposal = proposals[table]
            day = proposal["as_of_date"]
            previous = prior.get(table, {})
            existing = warehouse.read(conn, table)
            if existing and not previous:
                raise ValueError(f"Untracked target data: {table}")
            if previous and (len(existing) != previous["actual_rows"] or
                    content_hash(table, existing) != previous["verified_content_sha256"]):
                raise ValueError(f"Target changed after last verification: {table}")
            if previous:
                loader._compare_totals(previous["expected_totals"], loader._totals(table, existing))
            entry = conn.execute(f"SELECT report_json FROM {warehouse.table('_warehouse_state')} WHERE table_name=%s", ("daily_keys:" + table,)).fetchone()
            dates = entry["report_json"] if entry else {}
            merged, accepted, dates, ignored = merge_daily(table, existing, proposal["rows"], previous, dates, day, force=force)
            loader._validate_output(table, merged)
            contract = contracts()[table]
            columns, keys = list(contract["columns"]), contract["primary_key"]
            fields = columns + [name + "_cents" for name in MONEY.get(table, ())]
            records = [[convert(row[name], contract["columns"][name]["type"]) for name in columns] +
                       [int(Decimal(str(row[name])) * 100) for name in MONEY.get(table, ())] for row in accepted]
            bulk_upsert(conn, warehouse.table(table), table, fields, keys, records)
            # Verify the complete resulting key/content set, not just submitted rows.
            totals = loader._totals(table, merged)
            actual = warehouse.verify(conn, table, {"rows": merged, "expected_totals": totals})
            report = {"table": table, "destination": "postgres", "schema": warehouse.schema,
                "run_id": run_id, "business_key": loader.CONFLICT_KEYS[table],
                "source_dates": sorted(set(previous.get("source_dates", [])) | {day}),
                "as_of_date": max(day, previous.get("as_of_date", day)), "input_rows": proposal["input_rows"],
                "expected_rows": len(merged), "actual_rows": len(actual),
                "expected_totals": totals, "actual_totals": loader._totals(table, actual),
                "verified_content_sha256": content_hash(table, actual), "verified_at": loader._now(),
                "reconciliation_status": "PASSED", "load_strategy": "daily_keyed_upsert",
                "transaction_scope": "selected_tables_atomic", "daily_load_date": day,
                "daily_source_rows": len(proposal["rows"]), "daily_upserted_rows": len(accepted),
                "daily_ignored_older_rows": ignored, "daily_source_totals": proposal["expected_totals"],
                "daily_upserted_totals": loader._totals(table, accepted), "deleted_rows": 0,
                "processing_mode": "FORCE_REPROCESS" if force else "INCREMENTAL"}
            reports[table] = report
            for name, value in ((table, report), ("daily_keys:" + table, dates)):
                conn.execute(f"INSERT INTO {warehouse.table('_warehouse_state')} VALUES (%s,%s::jsonb) ON CONFLICT(table_name) DO UPDATE SET report_json=EXCLUDED.report_json", (name, json.dumps(value)))
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
    return reports
