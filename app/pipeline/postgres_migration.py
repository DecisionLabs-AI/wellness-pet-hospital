"""Read-only SQLite inventory and explicit migration/compare commands.

Never alter the source DB, verified backfill files, settings or credentials.
Source validation and SQL generation are available without a Cloud connection.
"""
import argparse
import json
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from .registry import MART_TASKS
from .sqlite_dwh import SQLiteWarehouse
from .postgres_dwh import PostgresWarehouse, PostgresWarehouseError, connect, content_hash, schema_ddl
from .tasks import stg_to_dwh as loader


@contextmanager
def sqlite_proposals(path):
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError("Source SQLite warehouse does not exist")
    with tempfile.TemporaryDirectory(prefix="wph-migration-readonly-") as directory:
        snapshot = Path(directory) / "warehouse.db"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(snapshot)) as dst:
                src.backup(dst)
        view = SQLiteWarehouse.__new__(SQLiteWarehouse)
        view.path = snapshot
        proposals, reports = {}, {}
        with closing(view.connect(readonly=True)) as conn:
            if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
                raise ValueError("Source SQLite integrity check failed")
            for table in MART_TASKS:
                report = view.report(table)
                if not report or report.get("reconciliation_status") != "PASSED":
                    raise ValueError(f"Missing verified source report: {table}")
                rows = view._read(conn, table)
                if len(rows) != report["actual_rows"] or loader._content_hash(table, rows) != report["verified_content_sha256"]:
                    raise ValueError(f"Source SQLite changed after verification: {table}")
                view._verify(conn, table, {"rows": rows, "expected_totals": report["expected_totals"]})
                proposals[table] = {**{k: v for k, v in report.items() if k not in {"rows", "destination", "schema"}}, "rows": rows}
                reports[table] = report
        first = next(iter(reports.values()))
        if any((r["source_dates"], r["as_of_date"]) != (first["source_dates"], first["as_of_date"]) for r in reports.values()):
            raise ValueError("Source SQLite tables have different verified cutoffs; finish the existing DWH load first")
        yield proposals


def inventory(proposals):
    return {"source": "SQLite read-only backup", "target_schema": PostgresWarehouse().schema,
            "tables": {table: {"rows": len(item["rows"]), "keys": loader.CONFLICT_KEYS[table],
                "as_of_date": item["as_of_date"], "source_dates": len(item["source_dates"]),
                "totals": item["expected_totals"], "canonical_sha256": content_hash(table, item["rows"])}
                for table, item in proposals.items()}}


def migrate(path, *, apply_schema=False):
    with sqlite_proposals(path) as proposals:
        warehouse = PostgresWarehouse()
        if apply_schema:
            warehouse.initialize()
        with connect(readonly=True) as conn:
            warehouse.validate_schema(conn)
            baseline = warehouse.reports(conn)
        for table, old in baseline.items():
            new = proposals.get(table)
            if new and (old["as_of_date"] > new["as_of_date"] or not set(old["source_dates"]).issubset(new["source_dates"])):
                raise PostgresWarehouseError("SQLite source is older or less complete than PostgreSQL; migration refused")
        run_id = "sqlite_migration__" + uuid4().hex[:12]
        reports = warehouse.publish_batch(proposals, run_id, baseline)
        result = compare_proposals(warehouse, proposals)
        return {"status": "VERIFIED", "run_id": run_id, "tables_committed_atomically": len(reports), **result}


def compare_proposals(warehouse, proposals):
    with connect(readonly=True) as conn:
        warehouse.validate_schema(conn)
        for table, proposal in proposals.items():
            warehouse.verify(conn, table, proposal)
    return {"comparison": "PASSED", **inventory(proposals)}


def export_sqlite_snapshot(path):
    """Compatibility extract for the frozen DS package, NOT the DWH target.

All PG tables are read in a single REPEATABLE READ transaction. The resulting
run-local, immutable model input is never uploaded as the PostgreSQL warehouse.
"""
    path = Path(path)
    if path.exists():
        raise ValueError("Refuse to overwrite an existing model input snapshot")
    warehouse = PostgresWarehouse()
    proposals = {}
    with connect(readonly=True) as conn:
        warehouse.validate_schema(conn)
        reports = warehouse.reports(conn)
        for table in MART_TASKS:
            report = reports.get(table)
            if not report or report.get("reconciliation_status") != "PASSED":
                raise ValueError(f"PostgreSQL has no verified report: {table}")
            rows = warehouse.read(conn, table)
            if len(rows) != report["actual_rows"] or content_hash(table, rows) != report["verified_content_sha256"]:
                raise ValueError(f"PostgreSQL changed after verification: {table}")
            proposal = {"rows": rows, "expected_totals": report["expected_totals"], "source_dates": report["source_dates"],
                        "as_of_date": report["as_of_date"], "input_rows": len(rows)}
            warehouse.verify(conn, table, proposal)
            proposals[table] = proposal
        first = next(iter(proposals.values()))
        if any((p["source_dates"], p["as_of_date"]) != (first["source_dates"], first["as_of_date"]) for p in proposals.values()):
            raise ValueError("PostgreSQL model input tables have different verified coverage")
    snapshot = SQLiteWarehouse(path)
    for table, proposal in proposals.items():
        snapshot.publish(table, proposal, "postgres_model_input_extract")
    return {"engine": "PostgreSQL", "schema": warehouse.schema, "verified_cutoff": first["as_of_date"],
            "source_reports": {table: report["verified_content_sha256"] for table, report in reports.items()},
            "local_model_input_format": "immutable SQLite compatibility extract"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["ddl", "plan", "migrate", "compare"])
    parser.add_argument("--sqlite", default="data/warehouse.db")
    parser.add_argument("--apply-schema", action="store_true", help="Explicitly create dedicated target schema/tables; never ALTER existing tables")
    args = parser.parse_args()
    if args.command == "ddl":
        print(schema_ddl())
        return
    if args.command == "migrate":
        result = migrate(args.sqlite, apply_schema=args.apply_schema)
    else:
        with sqlite_proposals(args.sqlite) as proposals:
            result = inventory(proposals) if args.command == "plan" else compare_proposals(PostgresWarehouse(), proposals)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
