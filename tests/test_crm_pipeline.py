"""CRM integration checks use synthetic SQLite only; never Drive/backfill data."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.config import settings
from app.pipeline.sqlite_dwh import SQLiteWarehouse
from app.pipeline.tasks import stg_to_dwh as loader
from app.pipeline.tasks.dwh_to_crm import CrmRunContext, TASKS, digest
from app.pipeline.crm.warehouse_loader import WarehouseLoader, REQUIRED_COLUMNS
from support import valid_row


def fixture_warehouse(root, visit_days=None):
    """Two nonconsecutive Pet IDs, one branch, five uneven SERVICE gaps."""
    days = visit_days or ["2026-11-01", "2026-11-02", "2026-11-05", "2026-11-09", "2026-11-15"]
    as_of = "2026-11-16"
    store = SQLiteWarehouse(root / "warehouse.db")
    for table in REQUIRED_COLUMNS:
        result = []
        for day_index, day in enumerate(days):
            source = {name: [valid_row(name)] for name in loader.SOURCES[table]}
            for records in source.values():
                for record in records:
                    for name in record:
                        if name.endswith("_at"):
                            record[name] = f"{day}T09:00:00+07:00"
            for name in ("pets", "visits", "invoices", "invoice_items"):
                if name in source:
                    source[name] = [dict(source[name][0]) for _ in range(2)]
                    for index, record in enumerate(source[name]):
                        key = day_index * 10 + index + 1
                        if "pet_id" in record:
                            record["pet_id"] = str([101, 205][index])
                        if "visit_id" in record:
                            record["visit_id"] = str(key)
                        if "invoice_id" in record:
                            record["invoice_id"] = str(key)
                        if "invoice_item_id" in record:
                            record.update(invoice_item_id=str(key), quantity="1", unit_price="200", unit_cost="50", discount_amount="0", total_amount="200")
                        if "invoice_date" in record:
                            record["invoice_date"] = day
                        if name == "visits":
                            record.update(status="COMPLETED", triaged_at="", doctor_started_at="", completed_at=f"{day}T09:30:00+07:00")
            if "branches" in source:
                source["branches"][0]["name"] = settings.crm_branch_name
            if "products" in source:
                source["products"][0].update(product_type="SERVICE", name="Consultation")
            result.extend(loader._build(table, day, source))
        contract = loader._dwh_schemas()[table]
        keys = contract["primary_key"]
        result = list({tuple(row[name] for name in keys): row for row in result}.values())
        store.publish(table, {"rows": result, "source_dates": days + [as_of], "as_of_date": as_of,
                      "input_rows": len(result), "expected_totals": loader._totals(table, result)}, "fixture")
    return store, as_of


class CrmTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-crm-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        destination = patch.object(settings, "dwh_destination", "sqlite")
        destination.start()
        self.addCleanup(destination.stop)
        setting = patch.object(settings, "data_dir", self.root)
        setting.start()
        self.addCleanup(setting.stop)
        self.store, self.as_of = fixture_warehouse(self.root)

    def execute(self, run_id="crm_test", tasks=TASKS, parent=None):
        context = CrmRunContext(run_id, self.as_of, parent)
        for task in tasks:
            context.execute(task)
        return context

    def test_frozen_model_end_to_end_and_source_unchanged(self):
        before = digest(self.store.path)
        context = self.execute()
        manifest = json.loads((context.path / "manifest.json").read_text())
        self.assertEqual(manifest["counts"]["dashboard_pets"], 2)
        profile = context.read("pet_single_view.csv")
        self.assertEqual(set(profile.anonymous_pet_id), {"PET_00101", "PET_00205"})
        self.assertEqual(digest(self.store.path), before)
        self.assertEqual(manifest["status"], "VERIFIED")

    def test_dashboard_reads_dynamic_counts_and_preserves_stable_keys(self):
        self.execute()
        from dashboard.data_loader import load_published_snapshot
        from dashboard.reference_renderer import build_reference_html
        with patch.dict(os.environ, {"WPH_DATA_DIR": str(self.root)}):
            profile, segments, manifest = load_published_snapshot()
            self.assertEqual(len(profile), 2)  # not the handover's fixed 310
            html = build_reference_html(profile, segments)
        self.assertIn("PET_00205", html)
        self.assertNotIn("310 Eligible", html)
        self.assertEqual(int(segments.pets.sum()), manifest["counts"]["dashboard_pets"])

    def test_idempotent_rerun_does_not_duplicate_pet_profiles(self):
        first = self.execute("first")
        pointer = (first.root / "latest.json").read_bytes()
        second = self.execute("second")
        self.assertEqual((first.root / "latest.json").read_bytes(), pointer)
        self.assertEqual(first.read("pet_single_view.csv").to_dict("records"), second.read("pet_single_view.csv").to_dict("records"))

    def test_failed_publication_keeps_previous_latest(self):
        good = self.execute("good")
        pointer = (good.root / "latest.json").read_bytes()
        bad = self.execute("bad", TASKS[:-1])
        with (bad.path / "pet_single_view.csv").open("a") as source:
            source.write("tampered")
        with self.assertRaisesRegex(ValueError, "changed"):
            bad.execute("verify_and_publish")
        self.assertEqual((good.root / "latest.json").read_bytes(), pointer)

    def test_monthly_history_keeps_every_snapshot_and_month_comes_from_cutoff(self):
        first = self.execute("snap_a")
        manifest = json.loads((first.path / "manifest.json").read_text())
        self.assertEqual(manifest["score_month"], "2026-11")  # from score_as_of_date, not today
        self.assertEqual(manifest["snapshot_id"], "snap_a")
        before = {name: digest(first.path / name) for name in manifest["files"]}
        second = self.execute("snap_b")  # same month, same cutoff
        with self.assertRaises(FileExistsError):  # a snapshot folder is never reused or overwritten
            CrmRunContext("snap_a", self.as_of)
        for name, checksum in before.items():
            self.assertEqual(digest(first.path / name), checksum)
        self.assertEqual(json.loads((second.path / "manifest.json").read_text())["snapshot_id"], "snap_b")
        self.assertEqual(sorted(p.name for p in (first.root / "runs").iterdir()), ["snap_a", "snap_b"])

    def test_historical_backfill_cannot_replace_newer_active_snapshot(self):
        active = self.execute("active")
        pointer = (active.root / "latest.json").read_bytes()
        backfill = CrmRunContext("backfill", "2026-11-09")
        for task in TASKS[:-1]:
            backfill.execute(task)
        with self.assertRaisesRegex(ValueError, "Cannot replace a newer scoring cutoff"):
            backfill.execute("verify_and_publish")
        self.assertEqual((active.root / "latest.json").read_bytes(), pointer)
        self.assertTrue((active.path / "manifest.json").exists())  # the active snapshot is untouched

    def test_retry_publication_uses_checked_parent_stages(self):
        parent = self.execute("parent", TASKS[:-1])
        child = self.execute("retry", (TASKS[-1],), parent.run_id)
        self.assertTrue((child.path / "manifest.json").exists())
        self.assertEqual(child.state["parent_run_id"], "parent")

    def test_candidate_validation_failure_keeps_published_pointer(self):
        good = self.execute("good")
        pointer = (good.root / "latest.json").read_bytes()
        bad = self.execute("bad", TASKS[:-1])
        with patch("dashboard.data_loader.load_verified_snapshot", side_effect=ValueError("Invalid candidate")):
            with self.assertRaisesRegex(ValueError, "Invalid candidate"):
                bad.execute("verify_and_publish")
        self.assertEqual((good.root / "latest.json").read_bytes(), pointer)

    def test_missing_upstream_cannot_publish(self):
        context = CrmRunContext("missing", self.as_of)
        with self.assertRaisesRegex(ValueError, "upstream"):
            context.execute("verify_and_publish")

    def test_as_of_beyond_verified_coverage_fails(self):
        context = CrmRunContext("future", "2026-11-17")
        with self.assertRaisesRegex(ValueError, "verified source partition"):
            context.execute(TASKS[0])

    def test_source_change_after_dwh_verification_fails(self):
        with closing(sqlite3.connect(self.store.path)) as conn, conn:
            conn.execute("UPDATE dim_product SET product_name='changed'")
        context = CrmRunContext("changed", self.as_of)
        with self.assertRaisesRegex(ValueError, "changed after verification"):
            context.execute(TASKS[0])

    def test_zero_eligible_cohort_is_explicit_and_publishable(self):
        self.store, _ = fixture_warehouse(self.root, ["2026-11-15"])
        context = self.execute("empty")
        self.assertEqual(len(context.read("pet_single_view.csv")), 0)
        self.assertEqual(len(context.read("ineligible_pets.csv")), 2)

    def test_future_invoice_cannot_qualify_prior_visit(self):
        with closing(sqlite3.connect(self.store.path)) as conn, conn:
            conn.execute("UPDATE fct_invoice_lines SET invoice_date_key=20261115")
        reader = WarehouseLoader("sqlite:///" + str(self.store.path))
        self.assertTrue(reader.qualifying_visits("2026-11-09").empty)
        self.assertEqual(reader.source_status("2026-11-09")["qualifying_visit_records_through_as_of"], 0)

    def test_model_file_does_not_retrain(self):
        from app.pipeline.crm.config import MODEL_ARTIFACT
        before = digest(MODEL_ARTIFACT)
        self.execute()
        self.assertEqual(digest(MODEL_ARTIFACT), before)


if __name__ == "__main__":
    unittest.main()
