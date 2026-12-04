"""Local cumulative warehouse. Rebuild proposal → keyed upsert/prune → verify → commit.

One transaction per table, not one transaction across the whole DAG. No Drive
writes. Existing RAW/STG contracts and bounded-history transformation are reused.
Money is canonical decimal TEXT plus exact INTEGER *_cents for SQL aggregation.
"""

import json
import sqlite3
from contextlib import closing, nullcontext
from decimal import Decimal
from pathlib import Path

from ..config import settings
from .current_dwh import CurrentDwh


MONEY = {
    "dim_product": ("standard_selling_price",),
    "fct_invoice_lines": ("unit_price", "gross_amount", "discount_amount", "net_amount",
                          "unit_cost", "cost_amount", "margin_amount"),
    "fct_payments": ("paid_amount",),
}


def warehouse_path():
    return Path(settings.data_dir).resolve() / "warehouse.db"


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _legacy_employee_schema(conn):
    """Recognize only the exact old employee contract, not arbitrary drift."""
    from .tasks.stg_to_dwh import _dwh_schemas

    info = list(conn.execute('PRAGMA table_info("dim_employee")'))
    expected = [*_dwh_schemas()["dim_employee"]["columns"], "effective_from", "effective_to", "is_current"]
    keys = [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]
    expected_types = ["INTEGER" if rule["type"] in {"integer", "boolean"} else "TEXT"
                      for rule in _dwh_schemas()["dim_employee"]["columns"].values()] + ["TEXT", "TEXT", "INTEGER"]
    return ([row[1] for row in info] == expected and keys == ["employee_id", "effective_from"]
            and [row[2].upper() for row in info] == expected_types)


def _migrate_employee_on_publish(conn, proposal):
    """Replace the legacy table only while publishing a validated full proposal.

    Opening the app/database does not migrate it. Old rows remain recoverable in
    one internal archive, not an SCD2 dimension. DDL, new rows and report commit
    together in the caller's transaction; any pre-commit failure restores all.
    """
    if not _legacy_employee_schema(conn):
        return False
    from .tasks.stg_to_dwh import _dwh_schemas

    previous = conn.execute("SELECT report_json FROM _warehouse_state WHERE table_name='dim_employee'").fetchone()
    previous = json.loads(previous[0]) if previous else {}
    dates = proposal.get("source_dates", [])
    if not dates or not set(previous.get("source_dates", [])).issubset(dates):
        raise ValueError("Employee Type 1 migration requires all previously loaded STG dates; database unchanged")
    if previous.get("as_of_date", "") > proposal.get("as_of_date", ""):
        raise ValueError("Employee Type 1 migration cannot roll back the accepted cutoff")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('_dim_employee_before_type1','_dim_employee_type1_candidate')").fetchone():
        raise ValueError("Employee migration archive/candidate already exists; review before retry")
    for item in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if any(str(fk[2]).lower() == "dim_employee" for fk in conn.execute(f"PRAGMA foreign_key_list({_q(item[0])})")):
            raise ValueError("Employee migration has physical FK dependencies; a reviewed migration is required")
    definitions = []
    for name, rule in _dwh_schemas()["dim_employee"]["columns"].items():
        sql_type = "INTEGER" if rule["type"] in {"integer", "boolean"} else "TEXT"
        part = f"{_q(name)} {sql_type}" + (" NOT NULL" if rule.get("required") else "")
        if rule["type"] == "boolean":
            part += f" CHECK ({_q(name)} IN (0,1))"
        definitions.append(part)
    definitions.append('PRIMARY KEY ("employee_id")')
    conn.execute('CREATE TABLE "_dim_employee_type1_candidate" (' + ','.join(definitions) + ')')
    conn.execute('ALTER TABLE "dim_employee" RENAME TO "_dim_employee_before_type1"')
    conn.execute('ALTER TABLE "_dim_employee_type1_candidate" RENAME TO "dim_employee"')
    return True


class SQLiteWarehouse:
    def __init__(self, path=None):
        self.path = Path(path or warehouse_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        from .tasks.stg_to_dwh import _dwh_schemas

        with closing(self.connect()) as conn, conn:
            conn.execute("create table if not exists _warehouse_state (table_name text primary key, report_json text not null)")
            for table, contract in _dwh_schemas().items():
                definitions = []
                for name, rule in contract["columns"].items():
                    kind = rule["type"]
                    sql_type = "INTEGER" if kind in {"integer", "boolean"} else "TEXT"
                    # Decimal TEXT avoids binary floating-point currency rounding.
                    required = rule.get("required") or name in contract["primary_key"]
                    part = f"{_q(name)} {sql_type}" + (" NOT NULL" if required else "")
                    if kind == "boolean":
                        part += f" CHECK ({_q(name)} IN (0,1))"
                    definitions.append(part)
                definitions.extend(f"{_q(name + '_cents')} INTEGER NOT NULL" for name in MONEY.get(table, ()))
                definitions.append("PRIMARY KEY (" + ",".join(map(_q, contract["primary_key"])) + ")")
                conn.execute(f"CREATE TABLE IF NOT EXISTS {_q(table)} ({','.join(definitions)})")
                actual = [r[1] for r in conn.execute(f"PRAGMA table_info({_q(table)})")]
                expected = [*contract["columns"], *(name + "_cents" for name in MONEY.get(table, ()))]
                if actual != expected:
                    if table == "dim_employee" and _legacy_employee_schema(conn):
                        # Read-compatible until the user explicitly runs this task.
                        continue
                    raise ValueError(f"SQLite schema mismatch for {table}; database left unchanged, do not delete it")

    def connect(self, readonly=False):
        conn = (sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)
                if readonly else sqlite3.connect(self.path, timeout=30))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def report(self, table):
        with closing(self.connect(readonly=True)) as conn:
            row = conn.execute("select report_json from _warehouse_state where table_name=?", (table,)).fetchone()
        return json.loads(row[0]) if row else None

    def _read(self, conn, table):
        from .tasks.stg_to_dwh import _dwh_schemas
        columns = _dwh_schemas()[table]["columns"]
        return [dict(r) for r in conn.execute(f"SELECT {','.join(map(_q, columns))} FROM {_q(table)}")]

    def _verify(self, conn, table, proposal):
        from .tasks import stg_to_dwh as loader

        actual = self._read(conn, table)
        loader._validate_output(table, actual)
        if len(actual) != len(proposal["rows"]):
            raise ValueError(f"SQLite row count mismatch for {table}")
        totals = loader._totals(table, actual)
        loader._compare_totals(proposal["expected_totals"], totals)
        if loader._content_hash(table, proposal["rows"]) != loader._content_hash(table, actual):
            raise ValueError(f"SQLite content/business-key mismatch for {table}")
        for name in MONEY.get(table, ()):
            stored = conn.execute(f"SELECT {_q(name)}, {_q(name + '_cents')} FROM {_q(table)}")
            if any(int(Decimal(r[0]) * 100) != r[1] for r in stored):
                raise ValueError(f"SQLite exact-money mismatch for {table}.{name}")
        return actual, totals

    def publish(self, table, proposal, run_id, step=None):
        from .tasks import stg_to_dwh as loader

        contract = loader._dwh_schemas()[table]
        loader._validate_output(table, proposal["rows"])
        columns = list(contract["columns"])
        money = MONEY.get(table, ())
        all_columns = columns + [name + "_cents" for name in money]
        keys = contract["primary_key"]
        values = []
        for row in proposal["rows"]:
            record = []
            for name in columns:
                value, kind = row[name], contract["columns"][name]["type"]
                if value in (None, ""):
                    record.append(None)
                elif kind == "integer":
                    record.append(int(value))
                elif kind == "boolean":
                    record.append(int(str(value).lower() in {"true", "1", "yes", "y"}))
                elif kind == "decimal":
                    record.append(format(loader._money(value), "f") if name in money else str(value))
                else:
                    record.append(str(value))
            record += [int(loader._money(row[name]) * 100) for name in money]
            values.append(record)
        with closing(self.connect()) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                migrated = False
                if table == "dim_employee":
                    with step("ENSURE_EMPLOYEE_TYPE1") if step else nullcontext({}) as counts:
                        migrated = _migrate_employee_on_publish(conn, proposal)
                        counts.update(dimension_strategy="SCD_TYPE_1", business_key="employee_id",
                                      migrated_legacy_table=migrated)
                with step("UPSERT_SQLITE") if step else nullcontext({}) as counts:
                    placeholders = ",".join("?" for _ in all_columns)
                    updates = ",".join(f"{_q(n)}=excluded.{_q(n)}" for n in all_columns if n not in keys)
                    conn.executemany(f"INSERT INTO {_q(table)} ({','.join(map(_q, all_columns))}) VALUES ({placeholders}) "
                                     f"ON CONFLICT ({','.join(map(_q, keys))}) DO UPDATE SET {updates}", values)
                    # Prune only keys absent from the fully rebuilt historical proposal.
                    # Never infer deletion from a single day's missing record.
                    conn.execute(f"CREATE TEMP TABLE incoming_keys AS SELECT {','.join(map(_q, keys))} FROM {_q(table)} WHERE 0")
                    conn.executemany(f"INSERT INTO incoming_keys VALUES ({','.join('?' for _ in keys)})",
                                     [tuple(r[k] for k in keys) for r in proposal["rows"]])
                    match = " AND ".join(f"k.{_q(k)}={_q(table)}.{_q(k)}" for k in keys)
                    removed = conn.execute(f"DELETE FROM {_q(table)} WHERE NOT EXISTS (SELECT 1 FROM incoming_keys k WHERE {match})").rowcount
                    counts.update(submitted_rows=len(values), deleted_absent_keys=removed)
                with step("RECONCILE_SQLITE") if step else nullcontext({}) as counts:
                    actual, totals = self._verify(conn, table, proposal)
                    counts.update(expected_rows=len(proposal["rows"]), actual_rows=len(actual),
                                  expected_totals=proposal["expected_totals"], actual_totals=totals,
                                  reconciliation_status="PASSED")
                report = {k: v for k, v in proposal.items() if k != "rows"}
                report.update(table=table, destination="sqlite", run_id=run_id,
                              business_key=loader.CONFLICT_KEYS[table], expected_rows=len(values),
                              actual_rows=len(actual), actual_totals=totals, verified_at=loader._now(),
                              verified_content_sha256=loader._content_hash(table, actual),
                              reconciliation_status="PASSED", load_strategy="historical_rebuild_keyed_upsert_prune")
                if table == "dim_employee":
                    report["dimension_strategy"] = "SCD_TYPE_1"
                    if migrated or (self.report(table) or {}).get("legacy_archive_table"):
                        report["legacy_archive_table"] = "_dim_employee_before_type1"
                conn.execute("INSERT INTO _warehouse_state VALUES (?,?) ON CONFLICT(table_name) DO UPDATE SET report_json=excluded.report_json",
                             (table, json.dumps(report)))
                with step("COMMIT_SQLITE") if step else nullcontext({}):
                    conn.commit()
            except Exception:
                conn.rollback()
                raise
        # A new read-only connection must observe the committed rows, not only
        # the writer's uncommitted view. A failed fresh read is logged FAILED.
        with step("READ_BACK_SQLITE") if step else nullcontext({}) as counts:
            with closing(self.connect(readonly=True)) as conn:
                actual, totals = self._verify(conn, table, proposal)
            counts.update(expected_rows=len(values), actual_rows=len(actual), actual_totals=totals,
                          reconciliation_status="PASSED")
        return {"source_rows": proposal["input_rows"], "loaded_rows": len(actual),
                "target_path": self.path.as_uri() + "#" + table,
                "checksum": report["verified_content_sha256"],
                "message": f"SQLite verified: {len(actual)} unique rows across {len(proposal['source_dates'])} STG partitions through {proposal['as_of_date']}; keyed upsert, exact-money readback passed"}


class _ReportView:
    """Read previous SQLite cutoffs through the existing consolidation interface."""
    def __init__(self, warehouse):
        self.warehouse = warehouse

    def exists(self, path):
        return self.warehouse.report(Path(path).name.removesuffix(".reconciliation.json")) is not None

    def read_text(self, path):
        return json.dumps(self.warehouse.report(Path(path).name.removesuffix(".reconciliation.json")))


class SQLiteCurrentDwh(CurrentDwh):
    def __init__(self, stg_store, load_date, path=None):
        self.warehouse = SQLiteWarehouse(path)
        super().__init__(stg_store, _ReportView(self.warehouse), load_date)

    def publish(self, task, proposal, run_id, step):
        return self.warehouse.publish(task, proposal, run_id, step)
