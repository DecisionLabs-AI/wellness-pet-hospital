"""SQLite warehouse checks use disposable fixtures, never cloud data."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.pipeline.sqlite_dwh import SQLiteWarehouse, SQLiteCurrentDwh
from app.pipeline.tasks import stg_to_dwh as loader, raw_to_stg
from app.pipeline.registry import MART_TASKS
from app.storage import LocalZoneStorage
from support import valid_row, csv_text


class SQLiteDwhTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wph-sqlite-tests-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteWarehouse(self.root / "warehouse.db")
        self.stg = LocalZoneStorage(self.root / "stg")

    def proposal(self, table="dim_branch", day="2026-11-08", overrides=None):
        source = {name: [valid_row(name)] for name in loader.SOURCES[table]}
        if table == "fct_invoice_lines":
            source["invoice_items"][0].update(quantity="1", unit_price="0.10", unit_cost="0.03", discount_amount="0", total_amount="0.10")
        rows = loader._build(table, day, source)
        if overrides:
            rows[0].update(overrides)
        return {"rows": rows, "source_dates": [day], "as_of_date": day, "input_rows": 1,
                "expected_totals": loader._totals(table, rows)}

    def read(self, table):
        with closing(self.store.connect(readonly=True)) as conn:
            return self.store._read(conn, table)

    def test_creates_nine_analytical_tables_with_primary_keys(self):
        with closing(self.store.connect(readonly=True)) as conn:
            for table in MART_TASKS:
                self.assertTrue(any(r[5] for r in conn.execute(f'PRAGMA table_info("{table}")')))
        for table in MART_TASKS:
            result = self.store.publish(table, self.proposal(table), "test")
            self.assertEqual(result["loaded_rows"], 1)
            self.assertEqual(self.store.report(table)["reconciliation_status"], "PASSED")

    def test_upsert_rerun_updates_without_duplicates_and_prunes_only_proposal_absences(self):
        proposal = self.proposal()
        proposal["rows"].append({**proposal["rows"][0], "branch_id": 2})
        self.store.publish("dim_branch", proposal, "first")
        corrected = self.proposal(overrides={"branch_name": "Corrected"})
        self.store.publish("dim_branch", corrected, "second")
        self.store.publish("dim_branch", corrected, "third")
        self.assertEqual(len(self.read("dim_branch")), 1)
        self.assertEqual(self.read("dim_branch")[0]["branch_name"], "Corrected")

    def test_failed_reconciliation_rolls_back_rows_and_report(self):
        self.store.publish("dim_branch", self.proposal(), "before")
        before, report = self.read("dim_branch"), self.store.report("dim_branch")
        with patch.object(self.store, "_verify", side_effect=ValueError("readback mismatch")):
            with self.assertRaisesRegex(ValueError, "readback mismatch"):
                self.store.publish("dim_branch", self.proposal(overrides={"branch_name":"Bad write"}), "failed")
        self.assertEqual(self.read("dim_branch"), before)
        self.assertEqual(self.store.report("dim_branch"), report)

    def test_schema_validation_happens_before_writes(self):
        proposal = self.proposal(overrides={"branch_id": None})
        with self.assertRaisesRegex(ValueError, "Schema validation"):
            self.store.publish("dim_branch", proposal, "bad")
        self.assertEqual(self.read("dim_branch"), [])

    def test_money_uses_exact_integer_cents_and_decimal_text(self):
        self.store.publish("fct_invoice_lines", self.proposal("fct_invoice_lines"), "money")
        with closing(self.store.connect(readonly=True)) as conn:
            row = conn.execute("SELECT net_amount, typeof(net_amount), SUM(net_amount_cents), SUM(margin_amount_cents) FROM fct_invoice_lines").fetchone()
        self.assertEqual(tuple(row), ("0.10", "text", 10, 7))

    def test_fresh_connection_must_confirm_committed_rows(self):
        original = self.store._verify
        calls = []
        def verify(*args):
            calls.append(1)
            if len(calls) == 2:
                raise ValueError("fresh read failed")
            return original(*args)
        with patch.object(self.store, "_verify", side_effect=verify):
            with self.assertRaisesRegex(ValueError, "fresh read failed"):
                self.store.publish("dim_branch", self.proposal(), "test")
        self.assertEqual(len(calls), 2)

    def test_contract_mismatch_does_not_replace_existing_database(self):
        with closing(self.store.connect()) as conn, conn:
            conn.execute("alter table dim_branch add column incompatible text")
        with self.assertRaisesRegex(ValueError, "SQLite schema mismatch"):
            SQLiteWarehouse(self.store.path)
        self.assertTrue(self.store.path.exists())

    def test_real_loader_uses_history_and_no_drive_destination_writes(self):
        raw = LocalZoneStorage(self.root / "raw")
        for day, name in (("2026-09-01", "Old"), ("2026-09-02", "New")):
            raw.write_text(f"load_date={day}/branches.csv", csv_text("branches", [{**valid_row("branches"), "name": name}]))
            raw_to_stg.run("branches", day, "fixture", raw, self.stg)
        with patch.object(loader.settings, "dwh_destination", "sqlite"):
            for day in ("2026-09-02", "2026-09-01"):
                context = SQLiteCurrentDwh(self.stg, day, self.store.path)
                with patch.object(context.dwh, "write_text", create=True, side_effect=AssertionError("No exports")):
                    result = loader.run("dim_branch", day, self.stg, None, current_context=context)
                self.assertEqual(result["reconciliation_status"], "PASSED")
        self.assertEqual(self.read("dim_branch")[0]["branch_name"], "New")
        self.assertEqual(self.store.report("dim_branch")["source_dates"], ["2026-09-01", "2026-09-02"])

    def test_negative_mock_duration_remains_failure_not_silently_fixed(self):
        source = {name: [valid_row(name)] for name in loader.SOURCES["fct_visits"]}
        source["visits"][0].update(triaged_at="2026-11-08T09:05:00+07:00", doctor_started_at="2026-11-08T09:04:00+07:00")
        proposal = self.proposal("fct_visits")
        proposal["rows"] = loader._build("fct_visits", "2026-11-08", source)
        with self.assertRaisesRegex(ValueError, "BELOW_MIN"):
            self.store.publish("fct_visits", proposal, "bad-mock")
        self.assertEqual(self.read("fct_visits"), [])


if __name__ == "__main__":
    unittest.main()
