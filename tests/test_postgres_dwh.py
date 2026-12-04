"""Real PostgreSQL integration tests are opt-in and use disposable test schemas.

WPH_TEST_POSTGRES_DSN must point to a disposable LOCAL test server, never Supabase.
"""
import json
import os
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.config import settings
from pydantic import SecretStr
from app.pipeline import postgres_dwh as pg
from app.pipeline import postgres_migration as migration
from app.pipeline.registry import MART_TASKS
from app.pipeline.sqlite_dwh import SQLiteWarehouse
from app.pipeline.tasks import stg_to_dwh as loader
from support import valid_row
from app.postgres_explorer import validate_sql
from app.sql_explorer import ExplorerError


def verified_fixture(root):
    store = SQLiteWarehouse(root / "warehouse.db")
    day = "2026-11-08"
    for table in MART_TASKS:
        source = {name: [valid_row(name)] for name in loader.SOURCES[table]}
        if "branches" in source:
            source["branches"][0]["name"] = settings.crm_branch_name
        rows = loader._build(table, day, source)
        proposal = {"rows": rows, "source_dates": [day], "as_of_date": day,
                    "input_rows": len(rows), "expected_totals": loader._totals(table, rows)}
        store.publish(table, proposal, "test_source")
    return store


class PostgresContractTests(unittest.TestCase):
    def test_explorer_accepts_only_bounded_warehouse_selects(self):
        for query in ["SELECT 1", "SELECT count(*) FROM fct_visits",
                      "WITH x AS (SELECT visit_id FROM fct_visits) SELECT * FROM x",
                      "SELECT count(*) FROM fct_visits UNION ALL SELECT count(*) FROM fct_payments"]:
            self.assertTrue(validate_sql(query))
        for query in ["DELETE FROM dim_branch", "SELECT 1; SELECT 2", "SELECT pg_sleep(99)",
                      "SELECT * FROM pg_catalog.pg_roles", "SELECT * FROM _warehouse_state",
                      "SELECT * INTO new_table FROM fct_visits", "SELECT * FROM fct_visits FOR UPDATE",
                      "WITH x AS (DELETE FROM dim_branch RETURNING *) SELECT * FROM x",
                      "SELECT 'x'::regclass"]:
            with self.subTest(query=query), self.assertRaises(ExplorerError):
                validate_sql(query)

    def test_dedicated_schema_only(self):
        for name in ["public", "auth", "storage", "pg_temp", "dbt_core;drop table x", "Bad-Name"]:
            with self.assertRaises(pg.PostgresWarehouseError):
                pg.schema_name(name)
        self.assertEqual(pg.schema_name("dbt_core"), "dbt_core")

    def test_ddl_uses_existing_nine_contracts_and_native_exact_types(self):
        ddl = pg.schema_ddl()
        self.assertEqual(ddl.count('CREATE TABLE IF NOT EXISTS "dbt_core"."'), 9)
        self.assertIn('"net_amount" NUMERIC', ddl)
        self.assertIn('"net_amount_cents" BIGINT NOT NULL CHECK', ddl)
        self.assertIn('"check_in_at" TIMESTAMPTZ', ddl)
        self.assertIn('DEFERRABLE INITIALLY DEFERRED', ddl)
        self.assertNotIn("DROP TABLE", ddl)

    def test_timezone_offsets_compare_by_same_instant(self):
        with tempfile.TemporaryDirectory() as directory:
            source = verified_fixture(Path(directory))
            with migration.sqlite_proposals(source.path) as proposals:
                row = proposals["fct_visits"]["rows"][0]
                shifted = {**row, "check_in_at": "2026-11-08T02:00:00+00:00"}
                self.assertEqual(pg.content_hash("fct_visits", [row]), pg.content_hash("fct_visits", [shifted]))

    def test_timestamp_without_offset_is_refused(self):
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            pg.convert("2026-11-08T09:00:00", "timestamp")

    def test_connection_config_is_secret_and_disabled_by_default(self):
        self.assertNotIn("password", str(SecretStr("password")))
        with patch.object(settings, "postgres_dsn", SecretStr("")):
            with self.assertRaisesRegex(ValueError, "not configured"):
                with pg.connect():
                    pass


@unittest.skipUnless(os.environ.get("WPH_TEST_POSTGRES_DSN"), "No disposable local PostgreSQL configured")
class PostgresIntegrationTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        self.dsn = os.environ["WPH_TEST_POSTGRES_DSN"]
        if conninfo_to_dict(self.dsn).get("host") not in {"127.0.0.1", "localhost"}:
            self.fail("Tests must not connect to a remote database")
        self.schema = "wph_test_" + uuid4().hex[:10]
        self.temp = tempfile.TemporaryDirectory(prefix="wph-pg-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for key, value in {"postgres_dsn": SecretStr(self.dsn), "postgres_schema": self.schema, "data_dir": self.root}.items():
            setting = patch.object(settings, key, value)
            setting.start()
            self.addCleanup(setting.stop)
        self.warehouse = pg.PostgresWarehouse()
        self.warehouse.initialize()
        self.source = verified_fixture(self.root)
        self.addCleanup(self.cleanup_schema)

    def cleanup_schema(self):
        # Explicit, randomly named test-only schema. No production schema drops.
        import psycopg
        with psycopg.connect(self.dsn) as conn:
            conn.execute(f"DROP SCHEMA {pg.q(self.schema)} CASCADE")

    def test_sqlite_migration_and_fresh_connection_parity(self):
        before = self.source.path.read_bytes()
        result = migration.migrate(self.source.path)
        self.assertEqual(result["tables_committed_atomically"], 9)
        self.assertEqual(result["comparison"], "PASSED")
        self.assertEqual(self.source.path.read_bytes(), before)

    def test_repeat_migration_is_idempotent(self):
        migration.migrate(self.source.path)
        migration.migrate(self.source.path)
        self.assertTrue(all(t["rows"] == 1 for t in self.warehouse.status()["tables"]))

    def test_daily_upsert_preserves_other_keys_and_master_freshness(self):
        migration.migrate(self.source.path)
        with migration.sqlite_proposals(self.source.path) as source:
            original = source['dim_branch']['rows'][0]
            def publish(day, records):
                proposal = {'rows':records, 'source_dates':[day], 'as_of_date':day,
                    'input_rows':len(records), 'expected_totals':{}, 'load_strategy':'daily_keyed_upsert'}
                with pg.connect(readonly=True) as conn:
                    baseline = self.warehouse.reports(conn)
                return self.warehouse.publish_batch({'dim_branch':proposal}, 'daily_test', baseline)['dim_branch']
            newest = {**original, 'branch_name':'NEWEST'}
            second = {**original, 'branch_id':2}
            first = publish('2026-11-10', [newest, second])
            again = publish('2026-11-10', [newest, second])
            self.assertEqual(first['actual_rows'], again['actual_rows'])
            self.assertEqual(again['actual_rows'], 2)
            old = publish('2026-11-08', [{**original, 'branch_name':'OLD'}])
            self.assertEqual(old['daily_ignored_older_rows'], 1)
            self.assertEqual(old['daily_upserted_rows'], 0)
            self.assertEqual(old['actual_rows'], 2)
            with pg.connect(readonly=True) as conn:
                self.assertEqual(len(self.warehouse.reports(conn)), 9)
                self.assertEqual(next(r for r in self.warehouse.read(conn,'dim_branch') if r['branch_id']=='1')['branch_name'],'NEWEST')

    def test_daily_fact_correction_verifies_money_without_duplication(self):
        migration.migrate(self.source.path)
        with migration.sqlite_proposals(self.source.path) as source:
            proposal = source['fct_invoice_lines']
            # Quantity/price/cost stay internally consistent; revise a line's discount.
            record = proposal['rows'][0]
            record.update(discount_amount='1', net_amount=str(Decimal(record['gross_amount'])-1),
                          margin_amount=str(Decimal(record['gross_amount'])-1-Decimal(record['cost_amount'])))
            proposal.update(load_strategy='daily_keyed_upsert', expected_totals=loader._totals('fct_invoice_lines',[record]))
            one = self.warehouse.publish_batch({'fct_invoice_lines':proposal},'correction')
            record['loaded_at'] = '2026-11-20T12:34:56+00:00'
            two = self.warehouse.publish_batch({'fct_invoice_lines':proposal},'repeat_correction')
            self.assertEqual(one['fct_invoice_lines']['actual_rows'],1)
            self.assertEqual(two['fct_invoice_lines']['actual_totals'],proposal['expected_totals'])
            self.assertEqual(two['fct_invoice_lines']['daily_upserted_rows'],0)
            self.assertEqual(two['fct_invoice_lines']['verified_content_sha256'],
                             one['fct_invoice_lines']['verified_content_sha256'])

    def test_real_runner_prepares_all_tables_and_commits_once(self):
        from app import db
        from app.pipeline import runner
        from app.storage import LocalZoneStorage
        from app.pipeline.registry import RAW_ENTITIES
        from support import csv_text
        from app.pipeline.tasks import raw_to_stg
        store = LocalZoneStorage(self.root / "stg")
        raw = LocalZoneStorage(self.root / "raw")
        for entity in RAW_ENTITIES:
            record = valid_row(entity)
            if entity == "invoice_items":
                record["total_amount"] = "90.00"
            raw.write_text("load_date=2026-11-08/" + entity + ".csv", csv_text(entity, [record]))
            raw_to_stg.run(entity, "2026-11-08", "fixture", raw, store)
        # STG is seeded directly (not via the RAW DAG), so bypass the batch gate.
        with patch.object(db, "DB_PATH", self.root / "operations.db"), patch.object(runner, "storage_backend", return_value=store), \
             patch.object(runner, "_verify_stg_batch", return_value=({"complete": True, "problems": []}, {})):
            db.init_db()
            with patch.object(runner.EXECUTOR, "submit"):
                run = runner.start_run("wph_stg_to_postgres", "2026-11-08", list(MART_TASKS))
            runner._execute_run(run["run_id"], "wph_stg_to_postgres", "2026-11-08", list(MART_TASKS), None)
            result = db.row("SELECT * FROM pipeline_run WHERE run_id=?", (run["run_id"],))
            self.assertEqual(result["status"], "SUCCESS", result["error_message"])
            self.assertEqual(result["reconciliation_status"], "PASSED")
            tasks = db.rows("SELECT * FROM task_run WHERE run_id=?", (run["run_id"],))
            self.assertTrue(all(t["phase"] == "COMMITTED_POSTGRES" and t["loaded_rows"] for t in tasks))
            self.assertEqual(len(self.warehouse.status()["tables"]), 9)

    def test_failed_batch_retry_does_not_resolve_alert_until_commit(self):
        from app import db
        from app.pipeline import runner
        from app.storage import LocalZoneStorage
        from app.pipeline.tasks import raw_to_stg
        from support import csv_text
        store, raw = LocalZoneStorage(self.root / "stg"), LocalZoneStorage(self.root / "raw")
        raw.write_text("load_date=2026-11-08/branches.csv", csv_text("branches"))
        raw_to_stg.run("branches", "2026-11-08", "fixture", raw, store)
        with patch.object(db, "DB_PATH", self.root / "operations.db"), patch.object(runner, "storage_backend", return_value=store), \
             patch.object(runner, "_verify_stg_batch", return_value=({"complete": True, "problems": []}, {})):
            db.init_db()
            def execute(parent=None, fail=False):
                with patch.object(runner.EXECUTOR, "submit"):
                    run = runner.start_run("wph_stg_to_postgres", "2026-11-08", ["dim_branch"], parent)
                context = patch.object(pg.PostgresCurrentDwh, "commit", side_effect=ValueError("test commit failed")) if fail else __import__("contextlib").nullcontext()
                with context:
                    runner._execute_run(run["run_id"], "wph_stg_to_postgres", "2026-11-08", ["dim_branch"], parent)
                return run["run_id"]
            failed = execute(fail=True)
            execute(failed, fail=True)
            task = db.row("SELECT * FROM task_run WHERE run_id=?", (failed,))
            self.assertEqual(task["phase"], "ROLLBACK_POSTGRES")
            self.assertEqual(task["loaded_rows"], 0)
            self.assertIsNone(task["resolved_at"])
            recovered = execute(failed)
            self.assertEqual(db.row("SELECT status FROM pipeline_run WHERE run_id=?", (recovered,))["status"], "SUCCESS")
            self.assertTrue(db.row("SELECT resolved_at FROM task_run WHERE run_id=?", (failed,))["resolved_at"])

    def test_select_only_login_queries_and_admin_is_refused(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from app import postgres_explorer as explorer
        migration.migrate(self.source.path)
        role = "wph_reader_" + uuid4().hex[:10]
        with psycopg.connect(self.dsn) as conn:
            conn.execute(f"CREATE ROLE {pg.q(role)} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
            conn.execute(explorer.reader_grants_sql(role))
        def cleanup_role():
            with psycopg.connect(self.dsn) as conn:
                conn.execute(f"DROP OWNED BY {pg.q(role)}")
                conn.execute(f"DROP ROLE {pg.q(role)}")
        self.addCleanup(cleanup_role)
        with patch.object(settings, "postgres_reader_dsn", SecretStr(make_conninfo(self.dsn, user=role))):
            self.assertEqual(len(explorer.catalog()["tables"]), 9)
            result = explorer.query("SELECT visit_id AS x, pet_key AS x FROM fct_visits")
            self.assertEqual(len(result["columns"]), len(result["rows"][0]))
            self.assertEqual(explorer.query("SELECT count(*) FROM fct_visits")["rows"], [[1]])
            with self.assertRaises(ExplorerError):
                explorer.query("SELECT pg_sleep(1)")
        with patch.object(settings, "postgres_reader_dsn", SecretStr(self.dsn)):
            with self.assertRaisesRegex(ExplorerError, "non-admin"):
                explorer.catalog()

    def test_late_foreign_key_failure_rolls_back_earlier_dimension_write(self):
        migration.migrate(self.source.path)
        with migration.sqlite_proposals(self.source.path) as proposals:
            proposals["dim_branch"]["rows"][0]["branch_name"] = "must roll back"
            proposals["fct_payments"]["rows"][0]["payer_customer_key"] = 999999
            with self.assertRaises(pg.PostgresWarehouseError):
                self.warehouse.publish_batch(proposals, "bad_fk")
        with pg.connect(readonly=True) as conn:
            self.assertEqual(self.warehouse.read(conn, "dim_branch")[0]["branch_name"], settings.crm_branch_name)
            self.assertNotEqual(self.warehouse.reports(conn)["dim_branch"]["run_id"], "bad_fk")

    def test_readback_failure_rolls_back_whole_batch(self):
        migration.migrate(self.source.path)
        with migration.sqlite_proposals(self.source.path) as proposals:
            proposals["dim_branch"]["rows"][0]["branch_name"] = "must roll back"
            with patch.object(self.warehouse, "verify", side_effect=ValueError("simulated readback mismatch")):
                with self.assertRaisesRegex(ValueError, "simulated"):
                    self.warehouse.publish_batch(proposals, "bad_readback")
        with pg.connect(readonly=True) as conn:
            self.assertEqual(self.warehouse.read(conn, "dim_branch")[0]["branch_name"], settings.crm_branch_name)

    def test_model_compatibility_extract_matches_postgres(self):
        migration.migrate(self.source.path)
        path = self.root / "model_input.db"
        result = migration.export_sqlite_snapshot(path)
        self.assertEqual(result["engine"], "PostgreSQL")
        view = SQLiteWarehouse(path)
        self.assertEqual(view.report("fct_visits")["actual_rows"], 1)
        with migration.sqlite_proposals(path) as proposals:
            self.assertEqual(migration.compare_proposals(self.warehouse, proposals)["comparison"], "PASSED")

    def test_postgres_snapshot_runs_all_frozen_model_stages(self):
        from test_crm_pipeline import fixture_warehouse
        from app.pipeline.tasks.dwh_to_crm import CrmRunContext, TASKS
        source, cutoff = fixture_warehouse(self.root)
        reference = source.report("fct_visits")
        for table in ("dim_customer", "dim_employee", "fct_payments"):
            day = "2026-11-15"
            inputs = {name: [valid_row(name)] for name in loader.SOURCES[table]}
            records = loader._build(table, day, inputs)
            source.publish(table, {"rows": records, "source_dates": reference["source_dates"],
                "as_of_date": cutoff, "input_rows": len(records),
                "expected_totals": loader._totals(table, records)}, "crm_fixture")
        migration.migrate(source.path)
        with patch.object(settings, "dwh_destination", "postgres"):
            context = CrmRunContext("pg_crm_fixture", cutoff)
            for task in TASKS:
                context.execute(task)
        manifest = json.loads((context.path / "manifest.json").read_text())
        self.assertEqual(manifest["counts"]["dashboard_pets"], 2)
        status = json.loads((context.path / "source_status.json").read_text())
        self.assertEqual(status["source_database"]["engine"], "PostgreSQL")

    def test_external_change_between_prepare_and_commit_is_refused(self):
        migration.migrate(self.source.path)
        with pg.connect(readonly=True) as conn:
            baseline = self.warehouse.reports(conn)
        with migration.sqlite_proposals(self.source.path) as proposals:
            self.warehouse.publish_batch(proposals, "other_writer")
            with self.assertRaisesRegex(ValueError, "changed while"):
                self.warehouse.publish_batch(proposals, "stale_writer", baseline)

    def test_tampered_cents_cannot_be_exported_for_model(self):
        migration.migrate(self.source.path)
        # Native DB CHECK also stops direct cents/decimal divergence.
        with self.assertRaises(pg.PostgresWarehouseError):
            with pg.connect() as conn:
                conn.execute(f"UPDATE {self.warehouse.table('fct_invoice_lines')} SET net_amount_cents=999")


if __name__ == "__main__":
    unittest.main()
