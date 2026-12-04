"""Opt-in PostgreSQL DWH: same contracts, exact money, one atomic batch.

Prepare from STG without holding a database transaction. Publish all selected
tables together under a cross-process advisory lock; rollback the entire batch
if any key, content, relationship or money verification fails. No implicit DDL.
"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

from ..config import settings
from .current_dwh import CurrentDwh
from .registry import MART_TASKS
from .sqlite_dwh import MONEY

RELATIONSHIPS = {
    "fct_visits": {"visit_date_key": ("dim_date", "date_key"), "follow_up_date_key": ("dim_date", "date_key"),
        "branch_key": ("dim_branch", "branch_id"), "owner_customer_key": ("dim_customer", "customer_id"),
        "brought_by_customer_key": ("dim_customer", "customer_id"), "pet_key": ("dim_pet", "pet_id"),
        "doctor_employee_key": ("dim_employee", "employee_id"), "nurse_employee_key": ("dim_employee", "employee_id")},
    "fct_invoice_lines": {"invoice_date_key": ("dim_date", "date_key"), "branch_key": ("dim_branch", "branch_id"),
        "bill_to_customer_key": ("dim_customer", "customer_id"), "pet_key": ("dim_pet", "pet_id"),
        "product_key": ("dim_product", "product_id"), "visit_id": ("fct_visits", "visit_id")},
    "fct_payments": {"payment_date_key": ("dim_date", "date_key"), "branch_key": ("dim_branch", "branch_id"),
        "bill_to_customer_key": ("dim_customer", "customer_id"), "payer_customer_key": ("dim_customer", "customer_id"),
        "invoice_id": None},
}


class PostgresWarehouseError(ValueError):
    pass


def schema_name(value=None):
    name = value or settings.postgres_schema
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name) or name in {"public", "auth", "storage", "information_schema"} or name.startswith("pg_"):
        raise PostgresWarehouseError("Use a dedicated lowercase PostgreSQL schema, for example dbt_core")
    return name


def q(name):
    return '"' + name.replace('"', '""') + '"'


def contracts():
    from .tasks.stg_to_dwh import _dwh_schemas
    return _dwh_schemas()


def sql_type(rule):
    return {"integer": "BIGINT", "boolean": "BOOLEAN", "date": "DATE", "timestamp": "TIMESTAMPTZ",
            "decimal": "NUMERIC"}.get(rule["type"], "TEXT")


def convert(value, kind):
    if value in (None, ""):
        return None
    if kind == "integer":
        return int(value)
    if kind == "boolean":
        return str(value).lower() in {"true", "1", "yes", "y"}
    if kind == "decimal":
        return Decimal(str(value))
    if kind == "date":
        return date.fromisoformat(str(value))
    if kind == "timestamp":
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise PostgresWarehouseError("Timestamp without UTC offset; correct the source before PostgreSQL loading")
        return stamp.astimezone(timezone.utc)
    return str(value)


class _CanonicalRows(list):
    """Output of canonical_rows for one table. Canonicalisation is idempotent, so passing this list back for the
    SAME table returns fresh copies of its rows instead of re-normalising and re-validating identical data."""

    def __init__(self, table, rows):
        super().__init__(rows)
        self.table = table


def canonical_rows(table, rows):
    if isinstance(rows, _CanonicalRows) and rows.table == table:
        return _CanonicalRows(table, [dict(row) for row in rows])
    return _CanonicalRows(table, _canonicalize(table, rows))


def _canonicalize(table, rows):
    from .schema import validate_contract_rows
    from .tasks.stg_to_dwh import _reject_invalid
    normalized, invalid = validate_contract_rows(contracts()[table], rows)
    _reject_invalid(table, invalid)
    for row in normalized:
        for name, rule in contracts()[table]["columns"].items():
            if row[name] == "":
                continue
            if rule["type"] == "timestamp":
                row[name] = convert(row[name], "timestamp").isoformat()
            elif rule["type"] == "decimal":
                row[name] = format(Decimal(row[name]).normalize(), "f")
    return normalized


def content_hash(table, rows):
    data = sorted(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in canonical_rows(table, rows))
    return hashlib.sha256("\n".join(data).encode()).hexdigest()


def schema_ddl(schema=None):
    """Deterministic, reviewable DDL; no ALTER/DROP and no credentials."""
    schema = schema_name(schema)
    statements = [f"CREATE SCHEMA IF NOT EXISTS {q(schema)}"]
    for table, contract in contracts().items():
        columns = []
        for name, rule in contract["columns"].items():
            required = rule.get("required") or name in contract["primary_key"]
            part = f"{q(name)} {sql_type(rule)}" + (" NOT NULL" if required else "")
            if rule.get("max_length") and rule["type"] == "string":
                part += f" CHECK (length({q(name)}) <= {int(rule['max_length'])})"
            if rule.get("min") is not None and rule["type"] in {"integer", "decimal"}:
                part += f" CHECK ({q(name)} >= {Decimal(str(rule['min']))})"
            columns.append(part)
        for field in MONEY.get(table, ()):
            columns.append(f"{q(field + '_cents')} BIGINT NOT NULL CHECK ({q(field + '_cents')} = {q(field)} * 100)")
        columns.append("PRIMARY KEY (" + ",".join(map(q, contract["primary_key"])) + ")")
        for field, parent in RELATIONSHIPS.get(table, {}).items():
            if parent and field in contract["columns"]:
                parent_table, pk = parent
                columns.append(f"FOREIGN KEY ({q(field)}) REFERENCES {q(schema)}.{q(parent_table)} ({q(pk)}) DEFERRABLE INITIALLY DEFERRED")
        statements.append(f"CREATE TABLE IF NOT EXISTS {q(schema)}.{q(table)} (" + ",\n  ".join(columns) + ")")
        for field in RELATIONSHIPS.get(table, {}):
            if field in contract["columns"]:
                statements.append(f"CREATE INDEX IF NOT EXISTS {q('ix_' + table + '_' + field)} ON {q(schema)}.{q(table)} ({q(field)})")
    statements.append(f"CREATE TABLE IF NOT EXISTS {q(schema)}._warehouse_state (table_name TEXT PRIMARY KEY, report_json JSONB NOT NULL)")
    return ";\n\n".join(statements) + ";\n"


def safe_error(exc):
    """Avoid leaking a DSN, credentials, source values or failing-row DETAIL."""
    code = getattr(exc, "sqlstate", None)
    constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
    if code:
        return PostgresWarehouseError(f"PostgreSQL rejected the batch (SQLSTATE {code}" + (f", constraint {constraint}" if constraint else "") + "). All batch writes rolled back; inspect schema, keys and source controls.")
    return PostgresWarehouseError("Cannot complete the PostgreSQL operation. Check server access and server-only connection configuration; no connection secret is shown.")


@contextmanager
def connect(*, readonly=False, reader=False, dsn=None):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from psycopg.rows import dict_row
    value = dsn or (settings.postgres_reader_dsn if reader else settings.postgres_dsn).get_secret_value()
    if not value:
        raise PostgresWarehouseError("PostgreSQL is not configured. Set WPH_POSTGRES_READER_DSN for SQL Explorer or WPH_POSTGRES_DSN for loading, server-side only.")
    try:
        info = conninfo_to_dict(value)
        if info.get("host", "localhost") not in {"localhost", "127.0.0.1", "::1"} and not info.get("sslmode"):
            value = make_conninfo(value, sslmode="require")
            info["sslmode"] = "require"
        if info.get("host", "localhost") not in {"localhost", "127.0.0.1", "::1"} and info.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
            raise PostgresWarehouseError("Remote PostgreSQL requires TLS; use sslmode=require or certificate verification")
        with psycopg.connect(value, connect_timeout=10, row_factory=dict_row, prepare_threshold=None,
                             application_name="wellness-pet-platform") as conn:
            conn.read_only = readonly
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            yield conn
    except PostgresWarehouseError:
        raise
    except psycopg.Error as exc:
        raise safe_error(exc) from None


class PostgresWarehouse:
    destination = "postgres"

    def __init__(self, schema=None):
        self.schema = schema_name(schema)

    def table(self, name):
        if name not in {*MART_TASKS, "_warehouse_state"}:
            raise PostgresWarehouseError("Table is outside the warehouse contract")
        return f"{q(self.schema)}.{q(name)}"

    def initialize(self):
        """Only the explicit setup command calls this; app startup never does."""
        with connect() as conn:
            conn.execute(schema_ddl(self.schema))
            self.validate_schema(conn)

    def validate_schema(self, conn):
        # Four catalog queries for all tables (previously four per table); the per-table checks are unchanged.
        tables = list(contracts())
        grouped = {name: {"columns": [], "keys": [], "foreign": [], "checks": []} for name in tables}
        for r in conn.execute("SELECT table_name,column_name,udt_name,is_nullable FROM information_schema.columns WHERE table_schema=%s AND table_name = ANY(%s) ORDER BY table_name, ordinal_position", (self.schema, tables)).fetchall():
            grouped[r["table_name"]]["columns"].append(r)
        for r in conn.execute("SELECT t.relname AS table_name, a.attname FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace JOIN unnest(i.indkey) WITH ORDINALITY k(attnum,ord) ON true JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.attnum WHERE i.indisprimary AND n.nspname=%s AND t.relname = ANY(%s) ORDER BY t.relname, k.ord", (self.schema, tables)).fetchall():
            grouped[r["table_name"]]["keys"].append(r)
        for r in conn.execute("""
                SELECT t.relname AS table_name, c.condeferrable, pn.nspname AS parent_schema, pt.relname AS parent_table,
                  ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(num,ord)
                        JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num ORDER BY k.ord) AS fields,
                  ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(num,ord)
                        JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.num ORDER BY k.ord) AS parent_fields
                FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
                JOIN pg_namespace n ON n.oid=t.relnamespace
                JOIN pg_class pt ON pt.oid=c.confrelid JOIN pg_namespace pn ON pn.oid=pt.relnamespace
                WHERE c.contype='f' AND n.nspname=%s AND t.relname = ANY(%s)
            """, (self.schema, tables)).fetchall():
            grouped[r["table_name"]]["foreign"].append(r)
        for r in conn.execute("""
                SELECT t.relname AS table_name, pg_get_constraintdef(c.oid) AS definition FROM pg_constraint c
                JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
                WHERE c.contype='c' AND n.nspname=%s AND t.relname = ANY(%s)
            """, (self.schema, tables)).fetchall():
            grouped[r["table_name"]]["checks"].append(r)
        for table, contract in contracts().items():
            found = grouped[table]["columns"]
            expected = list(contract["columns"]) + [name + "_cents" for name in MONEY.get(table, ())]
            if [r["column_name"] for r in found] != expected:
                raise PostgresWarehouseError(f"PostgreSQL schema mismatch: {self.schema}.{table}. Apply the reviewed migration; existing data was not altered.")
            type_names = {"BIGINT": "int8", "BOOLEAN": "bool", "DATE": "date", "TIMESTAMPTZ": "timestamptz", "NUMERIC": "numeric", "TEXT": "text"}
            for item in found:
                name = item["column_name"]
                rule = contract["columns"].get(name)
                expected_type = type_names[sql_type(rule)] if rule else "int8"
                if item["udt_name"] != expected_type:
                    raise PostgresWarehouseError(f"PostgreSQL column type mismatch: {table}.{name}")
                if (rule is None or rule.get("required") or name in contract["primary_key"]) and item["is_nullable"] != "NO":
                    raise PostgresWarehouseError(f"PostgreSQL nullable constraint mismatch: {table}.{name}")
            keys = grouped[table]["keys"]
            if [r["attname"] for r in keys] != contract["primary_key"]:
                raise PostgresWarehouseError(f"PostgreSQL primary key mismatch: {table}")
            foreign = grouped[table]["foreign"]
            for field, parent in RELATIONSHIPS.get(table, {}).items():
                if parent and not any(r["fields"] == [field] and r["parent_schema"] == self.schema
                        and r["parent_table"] == parent[0] and r["parent_fields"] == [parent[1]]
                        and r["condeferrable"] for r in foreign):
                    raise PostgresWarehouseError(f"PostgreSQL foreign key constraint mismatch: {table}.{field}")
            checks = grouped[table]["checks"]
            for field in MONEY.get(table, ()):
                if not any(field + "_cents" in r["definition"] and field in r["definition"] and "100" in r["definition"] for r in checks):
                    raise PostgresWarehouseError(f"PostgreSQL money CHECK constraint missing: {table}.{field}")

    def reports(self, conn):
        return {r["table_name"]: r["report_json"] for r in conn.execute(f"SELECT * FROM {self.table('_warehouse_state')} WHERE table_name = ANY(%s)", (list(MART_TASKS),))}

    def read(self, conn, table):
        columns = contracts()[table]["columns"]
        records = conn.execute(f"SELECT {','.join(map(q, columns))} FROM {self.table(table)}").fetchall()
        return canonical_rows(table, records)

    def verify(self, conn, table, proposal):
        from .tasks import stg_to_dwh as loader
        actual = self.read(conn, table)
        if len(actual) != len(proposal["rows"]) or content_hash(table, actual) != content_hash(table, proposal["rows"]):
            raise PostgresWarehouseError(f"PostgreSQL key/content/count reconciliation failed: {table}; batch rolled back")
        loader._compare_totals(proposal["expected_totals"], loader._totals(table, actual))
        fields = MONEY.get(table, ())
        if fields:  # one query for all money fields (was one per field); same per-field rule and error
            counts = conn.execute("SELECT " + ",".join(f"count(*) FILTER (WHERE {q(field + '_cents')} <> {q(field)} * 100) AS {q('n_' + field)}" for field in fields)
                                  + f" FROM {self.table(table)}").fetchone()
            for field in fields:
                if counts["n_" + field]:
                    raise PostgresWarehouseError(f"PostgreSQL exact-money readback failed: {table}.{field}")
        return actual

    def publish_batch(self, proposals, run_id, baseline=None, *, force=False):
        if proposals and all(p.get("load_strategy") == "daily_keyed_upsert" for p in proposals.values()):
            from .postgres_daily import publish_daily
            return publish_daily(self, proposals, run_id, baseline, force=force)
        from .tasks import stg_to_dwh as loader
        for table, proposal in proposals.items():
            loader._validate_output(table, proposal["rows"])
        reports = {}
        with connect() as conn:
            conn.execute("SET LOCAL statement_timeout = '10min'")
            conn.execute("SET LOCAL lock_timeout = '5s'")
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("wph:" + self.schema,))
            self.validate_schema(conn)
            if baseline is not None and self.reports(conn) != baseline:
                raise PostgresWarehouseError("PostgreSQL changed while this batch was preparing. Nothing loaded; retry from a fresh source snapshot.")
            for table in MART_TASKS:
                if table not in proposals:
                    continue
                proposal = proposals[table]
                if table not in self.reports(conn) and conn.execute(f"SELECT EXISTS(SELECT 1 FROM {self.table(table)}) AS present").fetchone()["present"]:
                    raise PostgresWarehouseError(f"Untracked existing data in {table}; refusing to replace it")
                contract = contracts()[table]
                columns = list(contract["columns"])
                fields = columns + [name + "_cents" for name in MONEY.get(table, ())]
                records = []
                for row in proposal["rows"]:
                    values = [convert(row[name], contract["columns"][name]["type"]) for name in columns]
                    values += [int(Decimal(str(row[name])) * 100) for name in MONEY.get(table, ())]
                    records.append(values)
                keys = contract["primary_key"]
                sql = f"INSERT INTO {self.table(table)} ({','.join(map(q, fields))}) VALUES ({','.join('%s' for _ in fields)}) ON CONFLICT ({','.join(map(q, keys))}) DO UPDATE SET " + ",".join(f"{q(name)}=EXCLUDED.{q(name)}" for name in fields if name not in keys)
                with conn.cursor() as cursor:
                    cursor.executemany(sql, records)
                conn.execute(f"CREATE TEMP TABLE incoming_{table} ON COMMIT DROP AS SELECT {','.join(map(q,keys))} FROM {self.table(table)} WHERE false")
                with conn.cursor() as cursor:
                    cursor.executemany(f"INSERT INTO incoming_{table} VALUES ({','.join('%s' for _ in keys)})", [[convert(row[k], contract["columns"][k]["type"]) for k in keys] for row in proposal["rows"]])
                match = " AND ".join(f"incoming.{q(k)}=target.{q(k)}" for k in keys)
                conn.execute(f"DELETE FROM {self.table(table)} target WHERE NOT EXISTS (SELECT 1 FROM incoming_{table} incoming WHERE {match})")
                actual = self.verify(conn, table, proposal)
                report = {key: value for key, value in proposal.items() if key != "rows"}
                report.update(table=table, destination="postgres", schema=self.schema, run_id=run_id,
                    business_key=loader.CONFLICT_KEYS[table], expected_rows=len(actual), actual_rows=len(actual),
                    actual_totals=loader._totals(table, actual), verified_at=loader._now(),
                    verified_content_sha256=content_hash(table, actual), reconciliation_status="PASSED",
                    load_strategy="historical_rebuild_keyed_upsert_prune", transaction_scope="selected_tables_atomic")
                reports[table] = report
                conn.execute(f"INSERT INTO {self.table('_warehouse_state')} VALUES (%s,%s::jsonb) ON CONFLICT(table_name) DO UPDATE SET report_json=EXCLUDED.report_json", (table, json.dumps(report)))
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        return reports

    def status(self):
        with connect(readonly=True) as conn:
            self.validate_schema(conn)
            reports = self.reports(conn)
            tables = [{"table": table, "rows": conn.execute(f"SELECT count(*) AS n FROM {self.table(table)}").fetchone()["n"], "last_verified_load": reports.get(table)} for table in MART_TASKS]
        return {"destination": "postgres", "path": self.schema, "exists": True, "tables": tables}


class _ReportView:
    def __init__(self, reports):
        self.reports = reports

    def exists(self, path):
        return path.split("/")[-1].split(".")[0] in self.reports

    def read_text(self, path):
        return json.dumps(self.reports[path.split("/")[-1].split(".")[0]])


class PostgresCurrentDwh(CurrentDwh):
    destination = "postgres"

    def __init__(self, stg_store, load_date, *, force=False, verified_sources=None):
        self.force = force  # Force Reprocess: re-upsert unchanged rows of this load date (still keyed, atomic)
        self.warehouse = PostgresWarehouse()
        with connect(readonly=True) as conn:
            self.warehouse.validate_schema(conn)
            self.baseline = self.warehouse.reports(conn)
        self.proposals = {}
        # entity -> {text, checksum, uri}: STG bytes already verified by checksum for THIS run's execution gate.
        self.verified_sources = dict(verified_sources or {})
        super().__init__(stg_store, _ReportView(self.baseline), load_date)

    def sources(self, dates, names):
        """Use the verified STG bytes for the load date; anything else falls back to a normal storage read."""
        from .tasks import raw_to_stg
        from .tasks import stg_to_dwh as loader
        verified = getattr(self, "verified_sources", {})
        reusable = [name for name in names if name in verified]
        if dates == [self.load_date] and len(reusable) == len(names):
            for name in names:
                if (self.load_date, name) in self.cache:
                    continue
                entry = verified[name]
                if raw_to_stg.stg_checksum(entry["text"]) != entry["checksum"]:  # must equal the verified batch
                    raise ValueError(f"Reused STG content does not match the verified batch: {name}.csv")
                self.cache[(self.load_date, name)] = loader._read(self.stg, self.load_date, name, source_text=entry["text"])
            return {self.load_date: {name: self.cache[(self.load_date, name)] for name in names}}
        return super().sources(dates, names)

    def source_uri(self, relative_path):
        """Storage URI of a source, from the verified listing when available (avoids per-file Drive lookups)."""
        name = relative_path.rsplit("/", 1)[-1].removesuffix(".csv")
        entry = getattr(self, "verified_sources", {}).get(name)
        if entry and entry.get("uri") and relative_path == f"load_date={self.load_date}/{name}.csv":
            return entry["uri"]
        return self.stg.uri(relative_path)

    def prepare(self, task):
        """Read ONLY the selected partition; never enumerate historical file contents."""
        from .tasks import stg_to_dwh as loader
        source = self.sources([self.load_date], loader.SOURCES[task])[self.load_date]
        records = loader._build(task, self.load_date, source)
        loader._validate_output(task, records)
        expected = loader._source_totals(task, source)
        loader._compare_totals(expected, loader._totals(task, records))
        primary_count = len(source[loader.SOURCES[task][0]])
        if task != "dim_date" and len(records) != primary_count:
            raise ValueError(f"Daily source/output count mismatch: {task}")
        return {"rows": records, "source_dates": [self.load_date], "as_of_date": self.load_date,
                "input_rows": primary_count, "expected_totals": expected,
                "load_strategy": "daily_keyed_upsert"}

    def publish(self, task, proposal, run_id, step):
        self.proposals[task] = proposal
        return {"source_rows": proposal["input_rows"], "loaded_rows": 0,
                "target_path": f"PostgreSQL:{self.warehouse.schema}.{task}",
                "message": "Prepared and validated; waiting for the atomic PostgreSQL batch commit"}

    def commit(self, run_id):
        return self.warehouse.publish_batch(self.proposals, run_id, self.baseline, force=self.force)
