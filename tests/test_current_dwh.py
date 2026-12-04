"""Cumulative DWH regression tests: synthetic temporary files only, no cloud writes."""

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.pipeline.tasks import raw_to_stg, stg_to_dwh as mart
from app.storage import LocalZoneStorage
from support import csv_text, valid_row


class CurrentDwhTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wph-current-tests-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw, self.stg, self.dwh = [LocalZoneStorage(self.root / zone) for zone in ("raw", "stg", "dwh")]
        mode = patch.object(mart.settings, "dwh_destination", "local")
        mode.start()
        self.addCleanup(mode.stop)

    def source(self, day, entity, overrides=None):
        records = [{**valid_row(entity), **value} for value in (overrides or [{}])]
        path = f"load_date={day}/{entity}.csv"
        self.raw.write_text(path, csv_text(entity, records))
        result = raw_to_stg.run(entity, day, "test", self.raw, self.stg)
        self.assertEqual(result["status"], "SUCCESS")

    def run_mart(self, task, day):
        return mart.run(task, day, self.stg, self.dwh, run_id=f"test__{day}")

    def current(self, task):
        return list(csv.DictReader(io.StringIO(self.dwh.read_text(f"current/{task}.csv"))))

    def report(self, task):
        return json.loads(self.dwh.read_text(f"current/{task}.reconciliation.json"))

    def visits(self, day, key):
        self.source(day, "pets")
        self.source(day, "visits", [{"visit_id": str(key), "check_in_at":f"{day}T09:00:00+07:00",
                                     "triaged_at":"", "doctor_started_at":"", "completed_at":""}])

    def test_facts_accumulate_dates_and_rerun_without_duplicate_keys(self):
        self.visits("2026-09-01", 101)
        self.visits("2026-09-02", 201)
        self.run_mart("fct_visits", "2026-09-02")
        first = self.current("fct_visits")
        self.assertEqual({r["visit_id"] for r in first}, {"101", "201"})
        self.run_mart("fct_visits", "2026-09-02")
        self.assertEqual(len(self.current("fct_visits")), 2)
        self.assertEqual(self.report("fct_visits")["source_dates"], ["2026-09-01", "2026-09-02"])

    def test_old_date_rerun_cannot_replace_newer_master_attributes(self):
        self.source("2026-09-01", "branches", [{"name":"Old"}])
        self.source("2026-09-02", "branches", [{"name":"New"}])
        self.run_mart("dim_branch", "2026-09-02")
        self.source("2026-09-01", "branches", [{"name":"Corrected old snapshot"}])
        self.run_mart("dim_branch", "2026-09-01")
        self.assertEqual(self.current("dim_branch")[0]["branch_name"], "New")
        self.assertEqual(self.report("dim_branch")["as_of_date"], "2026-09-02")
        self.assertEqual(self.report("dim_branch")["actual_rows"], 1)

    def test_corrected_old_file_removes_deleted_rows_and_reconciles_money(self):
        for day, invoice in (("2026-09-01", "101"), ("2026-09-02", "201")):
            self.source(day, "invoices", [{"invoice_id":invoice,"invoice_no":"INV-"+invoice}])
        self.source("2026-09-01", "invoice_items", [
            {"invoice_item_id":"101","invoice_id":"101","quantity":"2","unit_price":"10","discount_amount":"0","total_amount":"20"},
            {"invoice_item_id":"102","invoice_id":"101","quantity":"1","unit_price":"5","discount_amount":"0","total_amount":"5"}])
        self.source("2026-09-02", "invoice_items", [
            {"invoice_item_id":"201","invoice_id":"201","quantity":"1","unit_price":"30","discount_amount":"0","total_amount":"30"}])
        self.run_mart("fct_invoice_lines", "2026-09-02")
        self.assertEqual(len(self.current("fct_invoice_lines")), 3)
        self.source("2026-09-01", "invoice_items", [
            {"invoice_item_id":"101","invoice_id":"101","quantity":"2","unit_price":"90","discount_amount":"0","total_amount":"180"}])
        self.run_mart("fct_invoice_lines", "2026-09-01")
        self.assertEqual({r["invoice_item_id"] for r in self.current("fct_invoice_lines")}, {"101", "201"})
        report = self.report("fct_invoice_lines")
        self.assertEqual(report["expected_totals"]["net_amount"], "210.00")
        self.assertEqual(report["expected_totals"], report["actual_totals"])

    def test_reused_transaction_key_fails_before_overwriting_current(self):
        self.visits("2026-09-01", 101)
        self.run_mart("fct_visits", "2026-09-01")
        before = self.dwh.read_text("current/fct_visits.csv")
        self.visits("2026-09-02", 101)
        with self.assertRaisesRegex(ValueError, "Transaction key collision"):
            self.run_mart("fct_visits", "2026-09-02")
        self.assertEqual(before, self.dwh.read_text("current/fct_visits.csv"))
        self.assertFalse(self.dwh.exists("load_date=2026-09-02/fct_visits.csv"))

    def test_pet_first_last_visits_are_across_history_not_latest_day_only(self):
        for day, key in (("2026-09-01", 101), ("2026-09-02", 201)):
            self.visits(day, key)
            self.source(day, "species")
            self.source(day, "breeds")
        self.run_mart("dim_pet", "2026-09-02")
        row = self.current("dim_pet")[0]
        self.assertEqual(row["first_visit_date"], "2026-09-01")
        self.assertEqual(row["last_visit_date"], "2026-09-02")

    def test_current_readback_count_mismatch_is_not_success(self):
        self.source("2026-09-01", "branches")
        original = self.dwh.read_text
        with patch.object(self.dwh, "read_text", side_effect=lambda path: original(path).splitlines()[0]+"\n" if path=="current/dim_branch.csv" else original(path)):
            with self.assertRaisesRegex(ValueError, "Current DWH readback row count mismatch"):
                self.run_mart("dim_branch", "2026-09-01")
        self.assertFalse(self.dwh.exists("current/dim_branch.reconciliation.json"))

    def test_current_readback_financial_mismatch_is_not_success(self):
        self.source("2026-09-01", "invoices")
        self.source("2026-09-01", "payments", [{"amount":"12.34"}])
        original = self.dwh.read_text
        with patch.object(self.dwh, "read_text", side_effect=lambda path: original(path).replace("12.34","12.35") if path=="current/fct_payments.csv" else original(path)):
            with self.assertRaisesRegex(ValueError, "Financial reconciliation failed"):
                self.run_mart("fct_payments", "2026-09-01")

    def test_missing_previously_included_partition_fails_not_silent_data_loss(self):
        self.source("2026-09-01", "branches")
        self.source("2026-09-02", "branches")
        self.run_mart("dim_branch", "2026-09-02")
        old = self.dwh.read_text("current/dim_branch.csv")
        folder = self.stg.root / "load_date=2026-09-01"
        (folder / "branches.csv").unlink()
        folder.rmdir()
        with self.assertRaisesRegex(ValueError, "Previously included STG partition is missing"):
            self.run_mart("dim_branch", "2026-09-02")
        self.assertEqual(old, self.dwh.read_text("current/dim_branch.csv"))

    def test_unchanged_master_does_not_double_count_repeated_snapshots(self):
        for day in ("2026-09-01", "2026-09-02"):
            self.source(day, "branches")
        self.run_mart("dim_branch", "2026-09-02")
        report = self.report("dim_branch")
        self.assertEqual(report["input_rows"], 2)
        self.assertEqual(report["actual_rows"], 1)
        self.assertEqual(report["replaced_key_observations"], 1)


if __name__ == "__main__":
    unittest.main()
