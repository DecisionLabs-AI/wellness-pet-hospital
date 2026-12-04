"""Exercise orchestration against a disposable SQLite database and local zones."""

import tempfile
import json
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from app import db
from app.pipeline import runner
from app.pipeline.registry import RAW_ENTITIES, MART_TASKS
from app.storage import LocalZoneStorage
from support import csv_text, valid_row


class RunnerTests(unittest.TestCase):
    def test_full_pipeline_waits_for_each_new_child_and_stops_on_failure(self):
        for fail_at in (None, "wph_stg_to_postgres"):
            with self.subTest(fail_at=fail_at):
                seen = []
                def execute_child(run_id, dag, date, tasks, retry_parent):
                    self.assertEqual(date, "2026-11-08")
                    self.assertIsNone(retry_parent)
                    self.assertEqual(tasks, list(runner.DAGS[dag].tasks))
                    record = db.row("select * from pipeline_run where run_id=?", (run_id,))
                    self.assertEqual(record["status"], "QUEUED")
                    self.assertEqual(json.loads(record["metadata_json"])["orchestrator_run_id"], parent_id)
                    seen.append(dag)
                    with db.connection() as conn:
                        conn.execute("update pipeline_run set status=?,error_message=? where run_id=?",
                                     ("FAILED" if dag == fail_at else "SUCCESS",
                                      "Test failure" if dag == fail_at else None, run_id))

                dag = runner.FULL_PIPELINE_ID
                # Children are simulated here; the STG gate has its own tests.
                verified = {"complete": True, "problems": []}
                with patch.object(runner.EXECUTOR, "submit") as submit, \
                     patch.object(runner, "verify_stg_batch", return_value=verified):
                    parent_id = runner.start_run(dag, "2026-11-08")["run_id"]
                    with self.assertRaises(runner.ActiveRunError):
                        runner.start_run(runner.SCORE_ID, "2026-11-08")
                    execute_parent = runner._execute_run
                    with patch.object(runner, "_execute_run", side_effect=execute_child):
                        execute_parent(*submit.call_args.args[1:])
                    self.assertEqual(submit.call_count, 1)

                self.assertEqual(seen, list(runner.FULL_PIPELINE_STEPS[:2] if fail_at else runner.FULL_PIPELINE_STEPS))
                parent = db.row("select status from pipeline_run where run_id=?", (parent_id,))
                self.assertEqual(parent["status"], "FAILED" if fail_at else "SUCCESS")
                crm = db.row("select status,target_path from task_run where run_id=? and task_id=?", (parent_id, runner.OPS_ID))
                self.assertEqual(crm["status"], "BLOCKED" if fail_at else "SUCCESS")
                self.assertEqual(bool(crm["target_path"]), not fail_at)

    def test_drive_backup_failure_is_visible_and_task_retry_can_recover(self):
        context = SimpleNamespace(stg=self.stores["stg"], dwh=self.stores["mart"])
        payload = {"source_rows":1,"loaded_rows":1,"rejected_rows":0,"reconciliation_status":"PASSED"}
        with patch.object(runner.stg_to_dwh.settings, "dwh_destination", "sqlite"), \
             patch("app.pipeline.sqlite_dwh.SQLiteCurrentDwh", return_value=context), \
             patch.object(runner.stg_to_dwh, "run", return_value=payload), \
             patch("app.pipeline.warehouse_backup.backup_warehouse", side_effect=RuntimeError("Drive unavailable")):
            failed = self.execute(["dim_branch"], dag="wph_stg_to_sqlite")
        self.assertEqual(failed["status"], "FAILED")
        task = db.row("select * from task_run where run_id=?", (failed["run_id"],))
        self.assertEqual(task["error_type"], "BackupError")
        self.assertIn("committed locally", task["message"])
        self.assertTrue(db.rows("select * from task_event where task_run_id=? and phase='BACKUP_SQLITE_DRIVE' and status='FAILED'", (task["task_run_id"],)))
        with patch.object(runner.stg_to_dwh.settings, "dwh_destination", "sqlite"), \
             patch("app.pipeline.sqlite_dwh.SQLiteCurrentDwh", return_value=context), \
             patch.object(runner.stg_to_dwh, "run", return_value=payload), \
             patch("app.pipeline.warehouse_backup.backup_warehouse", return_value={"status":"VERIFIED"}):
            retried = self.execute(["dim_branch"], dag="wph_stg_to_sqlite", parent=failed["run_id"])
        self.assertEqual(retried["status"], "SUCCESS")
        self.assertTrue(db.row("select resolved_at from task_run where task_run_id=?", (task["task_run_id"],))["resolved_at"])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-runner-tests-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.stores = {zone: LocalZoneStorage(root / zone) for zone in ("raw", "stg", "mart")}
        for context in (
            patch.object(runner.stg_to_dwh.settings, "dwh_destination", "local"),
            patch.object(db, "DB_PATH", root / "operations.db"),
            patch.object(runner, "storage_backend", side_effect=self.stores.__getitem__),
            patch.object(runner.stg_to_dwh.settings, "supabase_url", ""),
            patch.object(runner.stg_to_dwh.settings, "supabase_service_role_key", ""),
        ):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()

    def execute(self, tasks, dag="wph_raw_to_stg", parent=None):
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run(dag, "2026-11-08", tasks, parent)
        runner._execute_run(queued["run_id"], dag, "2026-11-08", tasks, parent)
        return db.row("select * from pipeline_run where run_id=?", (queued["run_id"],))

    def source(self, entity="species", records=None):
        self.stores["raw"].write_text(
            f"load_date=2026-11-08/{entity}.csv", csv_text(entity, records)
        )

    def test_all_18_sources_complete_and_reconcile(self):
        for entity in RAW_ENTITIES:
            self.source(entity)
        run = self.execute(list(RAW_ENTITIES))
        self.assertEqual(run["status"], "SUCCESS")
        self.assertEqual(run["source_rows"], 18)
        self.assertEqual(run["loaded_rows"], 18)
        self.assertEqual(run["reconciliation_status"], "PASSED")
        tasks = db.rows("select status from task_run where run_id=?", (run["run_id"],))
        self.assertEqual(len(tasks), 18)
        self.assertTrue(all(task["status"] == "SUCCESS" for task in tasks))

    def test_all_dwh_tasks_require_real_readback_reconciliation(self):
        for entity in RAW_ENTITIES:
            record = valid_row(entity)
            if entity == "invoice_items":
                record["total_amount"] = "90.00"
            self.source(entity, [record])
        self.assertEqual(self.execute(list(RAW_ENTITIES))["status"], "SUCCESS")
        run = self.execute(list(MART_TASKS), dag="wph_stg_to_sqlite")
        self.assertEqual(run["status"], "SUCCESS")
        self.assertEqual(run["reconciliation_status"], "PASSED")
        tasks = db.rows("select * from task_run where run_id=?", (run["run_id"],))
        self.assertEqual(len(tasks), 9)
        for task in tasks:
            self.assertEqual(task["status"], "SUCCESS")
            events = db.rows("select * from task_event where task_run_id=? and phase='RECONCILE_DWH' and status='SUCCESS'", (task["task_run_id"],))
            self.assertEqual(len(events), 1)
            self.assertIn('"actual_rows": 1', events[0]["metadata_json"])

    def test_unverified_dwh_task_cannot_report_reconciliation_passed(self):
        with patch.object(runner.stg_to_dwh, "run", return_value={"source_rows":1,"loaded_rows":1,"rejected_rows":0}):
            run = self.execute(["dim_branch"], dag="wph_stg_to_sqlite")
        self.assertEqual(run["status"], "FAILED")
        self.assertEqual(run["reconciliation_status"], "FAILED")

    def test_unchanged_file_is_skipped_and_changed_file_is_reprocessed(self):
        self.source()
        first = self.execute(["species"])
        second = self.execute(["species"])
        task = db.row("select * from task_run where run_id=?", (second["run_id"],))
        self.assertEqual(task["status"], "SKIPPED")
        self.assertEqual(second["status"], "FAILED")  # full RAW batch is incomplete
        self.source(records=[{**valid_row("species"), "name": "Updated"}])
        third = self.execute(["species"])
        task = db.row("select * from task_run where run_id=?", (third["run_id"],))
        self.assertEqual(task["status"], "SUCCESS")
        self.assertNotEqual(
            task["checksum"],
            db.row("select checksum from task_run where run_id=?", (first["run_id"],))["checksum"],
        )

    def test_invalid_file_does_not_block_valid_source(self):
        self.source("species")
        self.stores["raw"].write_text("load_date=2026-11-08/breeds.csv", "wrong\n1\n")
        run = self.execute(["species", "breeds"])
        tasks = {
            task["task_id"]: task
            for task in db.rows("select * from task_run where run_id=?", (run["run_id"],))
        }
        self.assertEqual(run["status"], "FAILED")
        self.assertEqual(tasks["breeds"]["status"], "FAILED")
        self.assertEqual(tasks["species"]["status"], "SUCCESS")
        self.assertTrue(self.stores["stg"].exists("load_date=2026-11-08/species.csv"))

    def test_row_validation_failure_logs_locations_and_preserves_prior_stg(self):
        self.stores["stg"].write_text(
            "load_date=2026-11-08/species.csv", "previous verified output\n"
        )
        good = valid_row("species")
        self.source(records=[good, {**good, "species_id": "2", "name": ""}])
        failed = self.execute(["species"])
        task = db.row("select * from task_run where run_id=?", (failed["run_id"],))
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(
            (task["source_rows"], task["loaded_rows"], task["rejected_rows"]), (2, 0, 2)
        )
        self.assertIn("Row 3 | column name | REQUIRED", task["message"])
        self.assertIsNone(task["quarantine_path"])
        self.assertEqual(
            self.stores["stg"].read_text("load_date=2026-11-08/species.csv"),
            "previous verified output\n",
        )
        self.source(records=[{**good, "name": "Corrected"}])
        retried = self.execute(["species"], parent=failed["run_id"])
        self.assertEqual(retried["status"], "FAILED")  # selected file passed; full batch is incomplete
        self.assertTrue(
            db.row("select resolved_at from task_run where run_id=?", (failed["run_id"],))[
                "resolved_at"
            ]
        )

    def test_legacy_partial_success_is_not_reused_as_skipped(self):
        self.source()
        first = self.execute(["species"])
        with db.connection() as conn:
            conn.execute("update task_run set rejected_rows=1 where run_id=?", (first["run_id"],))
        second = self.execute(["species"])
        self.assertEqual(
            db.row("select status from task_run where run_id=?", (second["run_id"],))["status"],
            "SUCCESS",
        )

    def test_duplicate_active_run_is_rejected(self):
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run("wph_raw_to_stg", "2026-11-08", ["species"])
            with self.assertRaises(runner.ActiveRunError):
                runner.start_run("wph_raw_to_stg", "2026-11-08", ["species"])
        self.assertEqual(
            db.row("select status from pipeline_run where run_id=?", (queued["run_id"],))["status"],
            "QUEUED",
        )

    def test_dwh_current_publication_rejects_concurrent_other_date(self):
        with patch.object(runner.EXECUTOR, "submit"):
            runner.start_run("wph_stg_to_sqlite", "2026-11-08", ["dim_branch"])
            with self.assertRaises(runner.ActiveRunError):
                runner.start_run("wph_stg_to_sqlite", "2026-11-07", ["dim_branch"])
            # Independent RAW dates can still use the existing worker pool.
            runner.start_run("wph_raw_to_stg", "2026-11-07", ["species"])
            runner.start_run("wph_raw_to_stg", "2026-11-08", ["species"])

    def test_failure_is_logged_and_retry_resolves_parent_task(self):
        self.source()
        with patch.object(
            runner.raw_to_stg, "write", side_effect=RuntimeError("Simulated write failure")
        ):
            failed = self.execute(["species"])
        task = db.row("select * from task_run where run_id=?", (failed["run_id"],))
        self.assertEqual(failed["status"], "FAILED")
        self.assertIn("Simulated write failure", task["stack_trace"])
        retried = self.execute(["species"], parent=failed["run_id"])
        self.assertEqual(retried["status"], "FAILED")  # selected file passed; full batch is incomplete
        self.assertEqual(
            db.row("select attempt from task_run where run_id=?", (retried["run_id"],))["attempt"],
            2,
        )
        self.assertTrue(
            db.row("select resolved_at from task_run where run_id=?", (failed["run_id"],))[
                "resolved_at"
            ]
        )

    def test_failed_dimension_blocks_its_downstream_fact(self):
        def transform(task_id, *_, **kwargs):
            if task_id == "dim_branch":
                raise ValueError("Simulated invalid branch")
            return {"source_rows": 1, "loaded_rows": 1, "rejected_rows": 0,
                    "reconciliation_status": "PASSED"}

        with patch.object(runner.stg_to_dwh, "run", side_effect=transform):
            run = self.execute(
                ["dim_branch", "dim_customer", "fct_payments"], dag="wph_stg_to_sqlite"
            )
        tasks = {
            task["task_id"]: task
            for task in db.rows("select * from task_run where run_id=?", (run["run_id"],))
        }
        self.assertEqual(tasks["dim_branch"]["status"], "FAILED")
        self.assertEqual(tasks["dim_customer"]["status"], "SUCCESS")
        self.assertEqual(tasks["fct_payments"]["status"], "BLOCKED")

    def test_step_events_capture_real_boundaries_counts_and_checksum_skip(self):
        self.source()
        first = self.execute(["species"])
        events = db.rows(
            "select * from task_event where task_run_id=? order by event_id",
            (first["run_id"] + "__species",),
        )
        phases = {event["phase"] for event in events}
        self.assertEqual(
            phases,
            {"READ_SOURCE", "CHECK_SCHEMA", "CHECKSUM", "VALIDATE_CLEAN", "WRITE_STG", "VERIFY_STG", "RECONCILE"},
        )
        self.assertTrue(
            all(
                event["duration_ms"] is not None for event in events if event["status"] == "SUCCESS"
            )
        )
        self.assertTrue(
            all(event["duration_ms"] is None for event in events if event["status"] == "STARTED")
        )
        second = self.execute(["species"])
        skipped = db.rows(
            "select * from task_event where task_run_id=?", (second["run_id"] + "__species",)
        )
        self.assertNotIn("WRITE_STG", {event["phase"] for event in skipped})
        self.assertNotIn("VALIDATE_CLEAN", {event["phase"] for event in skipped})
        self.assertEqual(
            len(
                db.rows(
                    "select * from task_event where task_run_id=?", (first["run_id"] + "__species",)
                )
            ),
            len(events),
        )

    def test_preflight_failure_is_timed_and_failed_step_remains_after_retry(self):
        failed = self.execute(["species"])
        task = db.row("select * from task_run where run_id=?", (failed["run_id"],))
        self.assertIsNotNone(task["duration_ms"])
        self.assertIsNotNone(
            db.row(
                "select * from task_event where task_run_id=? and status='FAILED'",
                (task["task_run_id"],),
            )
        )
        self.source()
        self.execute(["species"], parent=failed["run_id"])
        self.assertIsNotNone(
            db.row(
                "select * from task_event where task_run_id=? and status='FAILED'",
                (task["task_run_id"],),
            )
        )

    def test_row_validation_records_failed_step_without_source_values(self):
        good = valid_row("species")
        self.source(records=[good, {**good, "species_id": "2", "name": ""}])
        run = self.execute(["species"])
        events = db.rows(
            "select * from task_event where task_run_id=?", (run["run_id"] + "__species",)
        )
        self.assertTrue(
            any(
                event["phase"] == "VALIDATE_CLEAN" and event["status"] == "FAILED"
                for event in events
            )
        )
        self.assertFalse(any(event["phase"] == "WRITE_STG" for event in events))
        self.assertTrue(all("name" not in event["metadata_json"] for event in events))


if __name__ == "__main__":
    unittest.main()
