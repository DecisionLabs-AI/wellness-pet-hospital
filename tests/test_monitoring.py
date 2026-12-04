"""Monitoring snapshots must not mix dates or resurrect historical errors."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db, main
from fastapi import HTTPException


class MonitoringTests(unittest.TestCase):
    def test_between_is_inclusive_for_tasks_alerts_and_both_chart_scopes(self):
        for index, day in enumerate(("2026-11-06", "2026-11-07", "2026-11-08", "2026-11-09")):
            self.add_run(f"day-{index}", day, f"10:0{index}", "FAILED", [("species", "FAILED")])
        for scope in ("all", "load_date"):
            data = main.monitoring(date_from="2026-11-07", date_to="2026-11-08", history_scope=scope)
            self.assertEqual(data["date_scope"], "range")
            self.assertIsNone(data["selected_load_date"])
            self.assertEqual({run["load_date"] for run in data["runs"]}, {"2026-11-07", "2026-11-08"})
            self.assertEqual(len(data["current_tasks"]), 2)
            self.assertEqual(len(data["alert_history"]), 2)
            self.assertEqual({run["load_date"] for run in data["history_runs"]}, {"2026-11-07", "2026-11-08"})
            self.assertEqual({task["load_date"] for task in data["task_duration_history"]}, {"2026-11-07", "2026-11-08"})

    def test_range_resolution_is_per_load_date_not_cross_date(self):
        self.add_run("failed", "2026-11-07", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("other-day-ok", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(date_scope="range")
        self.assertEqual(data["alert_history"][0]["resolution"], "ACTIVE")
        self.assertEqual(data["task_counts"]["failed"], 1)
        self.assertEqual(data["task_counts"]["success"], 1)
        self.add_run("fixed-same-day", "2026-11-07", "10:02", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(date_scope="range")
        self.assertEqual(data["alert_history"][0]["resolution"], "RESOLVED")
        self.assertEqual(data["alert_history"][0]["status"], "FAILED")
        self.assertEqual(data["alert_history"][0]["run_id"], "failed")

    def test_equal_bounds_open_bounds_all_dates_and_empty_range(self):
        self.add_run("a", "2026-11-07", "10:00", "SUCCESS", [("species", "SUCCESS")])
        self.add_run("b", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        one = main.monitoring(date_from="2026-11-07", date_to="2026-11-07")
        self.assertEqual(one["selected_load_date"], "2026-11-07")
        self.assertEqual(len(one["runs"]), 1)
        self.assertEqual(len(main.monitoring(date_from="2026-11-08")["runs"]), 1)
        self.assertEqual(len(main.monitoring(date_to="2026-11-07")["runs"]), 1)
        self.assertEqual(len(main.monitoring(date_scope="range")["runs"]), 2)
        self.assertEqual(main.monitoring(date_from="2026-12-01")["alert_history"], [])

    def test_invalid_or_conflicting_date_ranges_are_rejected(self):
        for kwargs in (
            {"date_from": "2026-11-09", "date_to": "2026-11-08"},
            {"date_from": "2026-02-30"}, {"date_to": "not-a-date"},
            {"load_date": "2026-11-08", "date_scope": "range"},
        ):
            with self.assertRaises(HTTPException) as caught:
                main.monitoring(**kwargs)
            self.assertEqual(caught.exception.status_code, 400)

    def test_range_status_filter_uses_latest_run_for_each_data_date(self):
        self.add_run("old-fail", "2026-11-07", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("new-ok", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(date_scope="range", status="FAILED")
        self.assertEqual([task["load_date"] for task in data["current_tasks"]], ["2026-11-07"])
        self.assertEqual(data["alert_history"][0]["resolution"], "ACTIVE")

    def test_sqlite_dag_migration_preserves_run_ids_tasks_and_retry_history(self):
        self.add_run("original-run-id", "2026-11-08", "14:00", "SUCCESS",
                     [("dim_branch", "SUCCESS")], dag="wph_stg_to_supabase")
        with db.connection() as conn:
            conn.execute("insert into dag_state values ('wph_stg_to_supabase',0)")
        main.startup()
        main.startup()  # Migration is idempotent, not a destructive rebuild.
        migrated = db.row("select * from pipeline_run where run_id='original-run-id'")
        self.assertEqual(migrated["dag_id"], "wph_stg_to_sqlite")
        self.assertEqual(migrated["status"], "SUCCESS")
        self.assertEqual(len(db.rows("select * from task_run where run_id='original-run-id'")), 1)
        self.assertEqual(db.row("select enabled from dag_state where dag_id='wph_stg_to_sqlite'")["enabled"], 0)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-monitor-tests-")
        self.addCleanup(temporary.cleanup)
        for context in (
            patch.object(db, "DB_PATH", Path(temporary.name) / "operations.db"),
            patch.object(main.settings, "monitor_target_seconds", 60),
        ):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()

    def add_run(self, run_id, date, clock, status, tasks, dag="wph_raw_to_stg"):
        started = f"2026-11-10T{clock}:00+00:00"
        with db.connection() as conn:
            conn.execute(
                "insert into pipeline_run(run_id,batch_id,dag_id,load_date,status,started_at,duration_ms,source_rows,loaded_rows,rejected_rows,reconciliation_status) values(?,?,?,?,?,?,50000,100,100,0,?)",
                (
                    run_id,
                    run_id,
                    dag,
                    date,
                    status,
                    started,
                    "PASSED" if status == "SUCCESS" else "FAILED",
                ),
            )
            for name, task_status in tasks:
                conn.execute(
                    "insert into task_run(task_run_id,run_id,task_id,status,phase,started_at,message) values(?,?,?,?,?,?,?)",
                    (
                        f"{run_id}__{name}",
                        run_id,
                        name,
                        task_status,
                        "VALIDATE_LOAD",
                        started,
                        f"{name}: {task_status}",
                    ),
                )

    def test_default_selects_one_latest_data_date(self):
        self.add_run("older-date", "2026-11-08", "15:00", "SUCCESS", [("species", "SUCCESS")])
        self.add_run("newer-date", "2026-11-09", "14:00", "SUCCESS", [("species", "SUCCESS")])
        self.add_run(
            "older-mart",
            "2026-11-08",
            "15:01",
            "SUCCESS",
            [("dim_branch", "SUCCESS")],
            dag="wph_stg_to_sqlite",
        )
        data = main.monitoring()
        self.assertEqual(data["selected_load_date"], "2026-11-09")
        self.assertEqual(len(data["runs"]), 1)
        self.assertNotIn("wph_stg_to_sqlite", data["latest_by_dag"])
        self.assertEqual(data["target_seconds"], 60)

    def test_new_success_removes_old_error_from_current_alerts(self):
        self.add_run("failed", "2026-11-08", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("fixed", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual(data["active_alerts"], [])
        self.assertEqual(data["task_counts"]["success"], 1)
        self.assertEqual(data["task_counts"]["failed"], 0)
        self.assertEqual(len(data["runs"]), 2)  # History remains available for the chart.
        self.assertEqual(len(data["alert_history"]), 1)
        self.assertEqual(data["alert_history"][0]["resolution"], "RESOLVED")
        self.assertEqual(data["alert_history"][0]["status"], "FAILED")
        self.assertEqual(data["alert_history"][0]["run_id"], "failed")

    def test_partial_retry_only_resolves_the_task_that_was_retried(self):
        self.add_run(
            "failed",
            "2026-11-08",
            "10:00",
            "FAILED",
            [("species", "FAILED"), ("customers", "FAILED")],
        )
        self.add_run("retry", "2026-11-08", "10:01", "SUCCESS", [("customers", "SUCCESS")])
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual([task["task_id"] for task in data["active_alerts"]], ["species"])
        self.assertEqual(data["task_counts"]["success"], 1)
        self.assertEqual(data["task_counts"]["failed"], 1)
        self.assertEqual(len(data["latest_by_dag"]["wph_raw_to_stg"]["tasks"]), 1)
        resolutions = {task["task_id"]: task["resolution"] for task in data["alert_history"]}
        self.assertEqual(resolutions, {"species": "ACTIVE", "customers": "RESOLVED"})

    def test_date_and_dag_filters_apply_to_tasks_and_alerts_too(self):
        self.add_run("other-date", "2026-11-09", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("raw", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        self.add_run(
            "mart",
            "2026-11-08",
            "10:02",
            "FAILED",
            [("dim_branch", "FAILED")],
            dag="wph_stg_to_sqlite",
        )
        data = main.monitoring(dag_id="wph_raw_to_stg", load_date="2026-11-08")
        self.assertEqual(data["visible_dags"], ["wph_raw_to_stg"])
        self.assertEqual(data["active_alerts"], [])
        self.assertEqual(len(data["current_tasks"]), 1)
        self.assertEqual(data["alert_history"], [])

    def test_failed_status_filter_does_not_select_a_historical_failure(self):
        self.add_run("old-failure", "2026-11-08", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("new-success", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(status="FAILED", load_date="2026-11-08")
        self.assertEqual(data["latest_by_dag"], {})
        self.assertEqual(data["active_alerts"], [])

    def test_skipped_is_counted_once_as_ready_and_blocked_is_not_root_failure(self):
        self.add_run(
            "run",
            "2026-11-08",
            "10:00",
            "FAILED",
            [("species", "SKIPPED"), ("customers", "FAILED"), ("pets", "BLOCKED")],
        )
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual(data["task_counts"]["success"], 1)
        self.assertEqual(data["task_counts"]["skipped"], 1)
        self.assertEqual(data["task_counts"]["failed"], 1)
        self.assertEqual(data["task_counts"]["blocked"], 1)

    def test_empty_selected_date_has_no_fake_success_or_zero_duration(self):
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual(data["selected_load_date"], "2026-11-08")
        self.assertEqual(data["latest_by_dag"], {})
        self.assertEqual(data["runs"], [])
        self.assertEqual(data["task_counts"]["success"], 0)
        self.assertEqual(data["alert_history"], [])

    def test_alert_history_preserves_superseded_failures(self):
        self.add_run("first-failure", "2026-11-08", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("second-failure", "2026-11-08", "10:01", "FAILED", [("species", "FAILED")])
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual(len(data["active_alerts"]), 1)
        self.assertEqual(len(data["alert_history"]), 2)
        self.assertEqual(data["alert_history"][0]["resolution"], "ACTIVE")
        self.assertEqual(data["alert_history"][1]["resolution"], "SUPERSEDED")

    def test_in_progress_retry_is_not_mislabeled_resolved(self):
        self.add_run("failed", "2026-11-08", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("retrying", "2026-11-08", "10:01", "RUNNING", [("species", "RUNNING")])
        data = main.monitoring(load_date="2026-11-08")
        self.assertEqual(data["active_alerts"], [])
        self.assertEqual(data["alert_history"][0]["resolution"], "RETRYING")

    def test_task_chart_history_is_scoped_and_preserves_unmeasured_attempts_as_na(self):
        self.add_run(
            "raw",
            "2026-11-08",
            "10:00",
            "FAILED",
            [
                ("customers", "SUCCESS"),
                ("pets", "FAILED"),
                ("visits", "BLOCKED"),
                ("products", "RUNNING"),
                ("species", "SKIPPED"),
                ("breeds", "SUCCESS"),
            ],
        )
        self.add_run("old-date", "2026-11-07", "09:00", "SUCCESS", [("customers", "SUCCESS")])
        self.add_run(
            "mart",
            "2026-11-08",
            "10:01",
            "SUCCESS",
            [("dim_pet", "SUCCESS")],
            dag="wph_stg_to_sqlite",
        )
        with db.connection() as conn:
            conn.execute("update task_run set duration_ms=1250 where task_id!='breeds'")
        data = main.monitoring(dag_id="wph_raw_to_stg", load_date="2026-11-08")
        history = data["task_duration_history"]
        self.assertEqual(
            {task["task_id"] for task in history}, {"customers", "pets", "species", "breeds"}
        )
        self.assertTrue(all(task["run_id"] == "raw" for task in history))
        self.assertTrue(
            all(
                task["duration_ms"] == (None if task["task_id"] == "breeds" else 1250)
                for task in history
            )
        )
        self.assertTrue(all(task["run_started_at"] for task in history))
        self.assertTrue(
            all("stack_trace" not in task and "source_path" not in task for task in history)
        )
        self.assertIn("visits", data["tasks_by_dag"]["wph_raw_to_stg"])
        self.assertNotIn("wph_stg_to_sqlite", data["tasks_by_dag"])

    def test_task_chart_history_keeps_ten_runs_per_dag_including_partial_retries(self):
        for index in range(12):
            self.add_run(
                f"raw-{index}",
                "2026-11-08",
                f"10:{index:02}",
                "SUCCESS",
                [("customers", "SUCCESS")],
            )
        self.add_run(
            "mart",
            "2026-11-08",
            "10:15",
            "SUCCESS",
            [("fct_visits", "SUCCESS")],
            dag="wph_stg_to_sqlite",
        )
        with db.connection() as conn:
            conn.execute("update task_run set duration_ms=0")
        history = main.monitoring(load_date="2026-11-08")["task_duration_history"]
        self.assertEqual(len(history), 11)
        raw_ids = {task["run_id"] for task in history if task["dag_id"] == "wph_raw_to_stg"}
        self.assertEqual(raw_ids, {f"raw-{index}" for index in range(2, 12)})
        self.assertTrue(all(task["duration_ms"] == 0 for task in history))

    def test_history_can_cross_load_dates_without_changing_health_snapshot(self):
        self.add_run("older", "2026-11-07", "10:00", "FAILED", [("species", "FAILED")])
        self.add_run("newer", "2026-11-08", "10:01", "SUCCESS", [("species", "SUCCESS")])
        data = main.monitoring(history_scope="all", history_limit=25)
        self.assertEqual(data["selected_load_date"], "2026-11-08")
        self.assertEqual(data["task_counts"]["failed"], 0)
        self.assertEqual(
            {run["load_date"] for run in data["history_runs"]}, {"2026-11-07", "2026-11-08"}
        )
        self.assertEqual(len(data["task_duration_history"]), 2)
        self.assertIsNone(data["task_duration_history"][0]["duration_ms"])
        self.assertEqual(data["history_limit"], 25)
        self.assertEqual(len(main.monitoring(history_scope="load_date")["history_runs"]), 1)

    def test_task_events_are_exposed_without_rewriting_legacy_summaries(self):
        self.add_run("old", "2026-11-08", "10:00", "SUCCESS", [("species", "SUCCESS")])
        self.assertEqual(main.get_run("old")["tasks"][0]["events"], [])
        with db.task_step("old__species", "TEST_PHASE") as counts:
            counts["source_rows"] = 7
        task = main.get_run("old")["tasks"][0]
        self.assertEqual([event["status"] for event in task["events"]], ["STARTED", "SUCCESS"])
        self.assertEqual(task["events"][1]["metadata"], {"source_rows": 7})
        self.assertIsNone(task["duration_ms"])


if __name__ == "__main__":
    unittest.main()
