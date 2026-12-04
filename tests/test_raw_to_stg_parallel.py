"""Bounded parallel RAW → STG: isolation, partial publication, retries and downstream gate."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.pipeline import runner
from app.pipeline.registry import RAW_ENTITIES
from app.pipeline.tasks import raw_to_stg
from app.storage import LocalZoneStorage
from support import csv_text, valid_row

DAY = "2026-11-08"


class SlowStore(LocalZoneStorage):
    """Real local files plus a delay, recording peak concurrent calls."""

    def __init__(self, root, delay=0.02):
        super().__init__(root)
        self.delay, self.active, self.peak, self.lock = delay, 0, 0, threading.Lock()
        self.writes, self.fail_write, self.fail_read, self.reads = [], {}, {}, []
        self.on_write = None

    def _enter(self):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    def _leave(self):
        with self.lock:
            self.active -= 1

    def read_text(self, relative_path):
        self._enter()
        try:
            time.sleep(self.delay)
            with self.lock:
                self.reads.append(relative_path)
            failures = self.fail_read.get(relative_path)
            if failures:
                raise failures.pop(0)
            return super().read_text(relative_path)
        finally:
            self._leave()

    def write_text(self, relative_path, text, mime_type="text/csv"):
        self._enter()
        try:
            time.sleep(self.delay)
            failures = self.fail_write.get(relative_path)
            if failures:
                exc = failures.pop(0)
                raise exc
            if self.on_write:
                self.on_write(relative_path)
            self.writes.append(relative_path)
            return super().write_text(relative_path, text, mime_type)
        finally:
            self._leave()


def stg_path(entity):
    return f"load_date={DAY}/{entity}.csv"


class ParallelRawToStgTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-parallel-tests-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.stores = {"raw": SlowStore(root / "raw"), "stg": SlowStore(root / "stg"),
                       "mart": LocalZoneStorage(root / "mart")}
        for context in (
            patch.object(db, "DB_PATH", root / "operations.db"),
            patch.object(runner, "storage_backend", side_effect=self.stores.__getitem__),
            patch.object(raw_to_stg, "_sleep", lambda _seconds: None),
        ):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()
        for entity in RAW_ENTITIES:
            self.source(entity)

    def source(self, entity, records=None):
        LocalZoneStorage.write_text(self.stores["raw"], stg_path(entity), csv_text(entity, records))

    def execute(self, tasks=RAW_ENTITIES, parent=None):
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run("wph_raw_to_stg", DAY, list(tasks), parent)
        runner._execute_run(queued["run_id"], "wph_raw_to_stg", DAY, list(tasks), parent)
        return db.row("select * from pipeline_run where run_id=?", (queued["run_id"],))

    def tasks(self, run):
        return {t["task_id"]: t for t in db.rows("select * from task_run where run_id=?", (run["run_id"],))}

    def test_concurrency_is_bounded_to_three_workers(self):
        run = self.execute()
        self.assertEqual(run["status"], "SUCCESS")
        self.assertEqual(self.stores["raw"].peak, 3)
        self.assertEqual(self.stores["stg"].peak, 3)
        self.assertEqual(len(self.stores["stg"].writes), 18)

    def test_per_file_status_checksum_and_time_are_persisted(self):
        run = self.execute()
        for task in self.tasks(run).values():
            self.assertEqual(task["status"], "SUCCESS")
            self.assertEqual(len(task["checksum"]), 64)
            self.assertGreater(task["duration_ms"], 0)
        batch = json.loads(run["metadata_json"])["stg_batch"]
        self.assertEqual(batch["max_workers"], 3)
        self.assertEqual(batch["validation_barrier"], "PASSED")
        self.assertTrue(batch["batch_complete"])
        self.assertEqual(set(batch["files"]), set(RAW_ENTITIES))
        self.assertTrue(all(f["checksum"] and f["duration_ms"] > 0 for f in batch["files"].values()))

    def test_invalid_visits_isolated_and_retried(self):
        good = valid_row("visits")
        self.source("visits", [{**good, "visit_id": ""}])
        failed = self.execute()
        tasks = self.tasks(failed)
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(tasks["visits"]["status"], "FAILED")
        self.assertEqual(sum(t["status"] == "SUCCESS" for t in tasks.values()), 17)
        self.assertEqual(len(self.stores["stg"].writes), 17)
        for dag in ("wph_stg_to_postgres", runner.OPS_ID):
            with self.assertRaisesRegex(ValueError, "visits: FAILED"):
                runner.start_run(dag, DAY)
        self.source("visits", [good])
        self.stores["stg"].writes.clear()
        retried = self.execute(["visits"], parent=failed["run_id"])
        self.assertEqual(retried["status"], "SUCCESS")
        self.assertEqual(self.stores["stg"].writes, [stg_path("visits")])
        self.assertTrue(runner.verify_stg_batch(DAY)["complete"])
        self.stores["stg"].writes.clear()
        self.execute()
        self.assertEqual(self.stores["stg"].writes, [])
        LocalZoneStorage.write_text(self.stores["stg"], stg_path("visits"), "tampered")
        self.assertFalse(runner.verify_stg_batch(DAY)["complete"])

    def test_write_failure_is_isolated_and_only_failed_file_is_retried(self):
        self.stores["stg"].fail_write[stg_path("pets")] = [RuntimeError("permanent write bug")]
        failed = self.execute()
        tasks = self.tasks(failed)
        self.assertEqual(tasks["pets"]["status"], "FAILED")
        self.assertEqual(sum(t["status"] == "SUCCESS" for t in tasks.values()), 17)
        self.assertFalse(runner.verify_stg_batch(DAY)["complete"])
        with self.assertRaisesRegex(ValueError, "pets: FAILED"):
            runner.start_run("wph_stg_to_postgres", DAY)

        self.stores["stg"].writes.clear()
        retried = self.execute(["pets"], parent=failed["run_id"])
        self.assertEqual(retried["status"], "SUCCESS")
        self.assertEqual(self.stores["stg"].writes, [stg_path("pets")])
        self.assertEqual(self.tasks(retried)["pets"]["attempt"], 2)
        self.assertTrue(runner.verify_stg_batch(DAY)["complete"])

    def test_retry_repairs_requested_file_but_changed_sibling_keeps_batch_incomplete(self):
        self.stores["stg"].fail_write[stg_path("pets")] = [RuntimeError("permanent write bug")]
        failed = self.execute()
        self.source("species", [{**valid_row("species"), "name": "Changed after success"}])
        self.stores["stg"].writes.clear()
        retried = self.execute(["pets"], parent=failed["run_id"])
        task = self.tasks(retried)["pets"]
        self.assertEqual(retried["status"], "FAILED")
        self.assertEqual(task["status"], "SUCCESS")
        self.assertIn("species: RAW missing or changed", retried["error_message"])
        self.assertEqual(self.stores["stg"].writes, [stg_path("pets")])

    def test_transient_io_is_retried_but_permanent_errors_are_not(self):
        self.stores["stg"].fail_write[stg_path("pets")] = [TimeoutError("timed out"), ConnectionResetError()]
        self.stores["stg"].fail_write[stg_path("visits")] = [PermissionError("forbidden"), None]
        run = self.execute()
        tasks = self.tasks(run)
        self.assertEqual(tasks["pets"]["status"], "SUCCESS")
        event = db.row("select metadata_json from task_event where task_run_id=? and phase='WRITE_STG' and status='SUCCESS'",
                       (tasks["pets"]["task_run_id"],))
        self.assertEqual(json.loads(event["metadata_json"])["io_attempts"], 3)
        self.assertEqual(tasks["visits"]["status"], "FAILED")
        self.assertEqual(tasks["visits"]["error_type"], "PermissionError")

    def test_validation_errors_are_never_auto_retried(self):
        with patch.object(raw_to_stg, "validate_rows", wraps=raw_to_stg.validate_rows) as validate:
            good = valid_row("species")
            self.source("species", [good, {**good, "species_id": "2", "name": ""}])
            self.execute(["species"])
        self.assertEqual(validate.call_count, 1)
        self.assertFalse(raw_to_stg.is_transient_io_error(ValueError("Schema mismatch")))
        self.assertFalse(raw_to_stg.is_transient_io_error(FileNotFoundError()))
        self.assertTrue(raw_to_stg.is_transient_io_error(TimeoutError()))

    def test_unchanged_files_skip_writes_and_missing_stg_output_is_rewritten(self):
        self.execute()
        self.stores["stg"].writes.clear()
        LocalZoneStorage.delete(self.stores["stg"], stg_path("visits"))
        second = self.execute()
        tasks = self.tasks(second)
        self.assertEqual(second["status"], "SUCCESS")
        self.assertEqual(self.stores["stg"].writes, [stg_path("visits")])
        self.assertEqual(tasks["visits"]["status"], "SUCCESS")
        self.assertEqual(sum(t["status"] == "SKIPPED" for t in tasks.values()), 17)

    def test_downstream_blocked_until_whole_stg_batch_verified(self):
        self.execute(["species"])
        for dag in ("wph_stg_to_postgres", runner.OPS_ID):
            with self.assertRaisesRegex(ValueError, "not verified and complete"):
                runner.start_run(dag, DAY)
        self.execute()
        with patch.object(runner.EXECUTOR, "submit"):
            self.assertEqual(runner.start_run("wph_stg_to_postgres", DAY)["status"], "QUEUED")

    def test_active_raw_run_blocks_downstream(self):
        self.execute()
        with patch.object(runner.EXECUTOR, "submit"):
            runner.start_run("wph_raw_to_stg", DAY, ["species"])
        self.assertIn("still in progress", runner.verify_stg_batch(DAY)["problems"][0])

    def test_sequential_and_parallel_produce_identical_stg_content(self):
        outputs = {}
        for workers in (1, 3):
            LocalZoneStorage.delete(self.stores["stg"], stg_path("species"))
            with patch.object(runner, "RAW_TO_STG_MAX_WORKERS", workers):
                with db.connection() as conn:  # force real re-writes for the comparison
                    for table in ("task_event", "task_run", "pipeline_run"):
                        conn.execute(f"delete from {table}")
                self.execute()
            outputs[workers] = {
                e: [line.rsplit(",", 6)[0] for line in LocalZoneStorage.read_text(self.stores["stg"], stg_path(e)).splitlines()]
                for e in RAW_ENTITIES
            }
        self.assertEqual(outputs[1], outputs[3])

    def test_missing_source_keeps_original_policy_no_auto_retry_then_user_retry(self):
        LocalZoneStorage.delete(self.stores["raw"], stg_path("species"))
        failed = self.execute()
        tasks = self.tasks(failed)
        self.assertEqual(tasks["species"]["status"], "FAILED")
        self.assertEqual(tasks["species"]["error_type"], "PreflightError")
        self.assertEqual(self.stores["raw"].reads.count(stg_path("species")), 1)  # no I/O retry
        self.assertTrue(all(t["status"] == "SUCCESS" for e, t in tasks.items() if e != "species"))
        self.assertEqual(len(self.stores["stg"].writes), 17)
        self.source("species")  # source becomes available; user presses Retry
        retry = [t["task_id"] for t in tasks.values() if t["status"] in ("FAILED", "BLOCKED")]
        retried = self.execute(retry, parent=failed["run_id"])
        self.assertEqual(retried["status"], "SUCCESS")
        self.assertEqual(self.tasks(retried)["species"]["attempt"], 2)
        self.assertTrue(runner.verify_stg_batch(DAY)["complete"])

    def test_transient_source_read_is_retried_separately_from_availability(self):
        self.stores["raw"].fail_read[stg_path("species")] = [TimeoutError("read timed out")]
        run = self.execute()
        task = self.tasks(run)["species"]
        self.assertEqual(task["status"], "SUCCESS")
        event = db.row("select metadata_json from task_event where task_run_id=? and phase='READ_SOURCE' and status='SUCCESS'",
                       (task["task_run_id"],))
        self.assertEqual(json.loads(event["metadata_json"])["io_attempts"], 2)

    def test_partially_written_batch_is_never_consumable(self):
        seen = []
        self.stores["stg"].on_write = lambda _path: seen.append(runner.verify_stg_batch(DAY)["complete"])
        self.stores["stg"].fail_write[stg_path("visits")] = [RuntimeError("write bug")]
        self.execute()
        self.assertEqual(len(seen), 17)
        self.assertFalse(any(seen))  # incomplete while every write was in flight
        self.assertFalse(runner.verify_stg_batch(DAY)["complete"])
        with self.assertRaisesRegex(ValueError, "visits: FAILED"):
            runner.start_run("wph_stg_to_postgres", DAY)

    def test_interrupted_run_left_running_blocks_downstream(self):
        self.execute()
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run("wph_raw_to_stg", DAY, ["species"])
        with db.connection() as conn:  # simulate a crash after some writes
            conn.execute("update pipeline_run set status='RUNNING' where run_id=?", (queued["run_id"],))
            conn.execute("update task_run set status='RUNNING',phase='WRITE_STG' where run_id=?", (queued["run_id"],))
        with self.assertRaisesRegex(ValueError, "still in progress"):
            runner.start_run("wph_stg_to_postgres", DAY)

    def test_raw_rewrite_refused_while_postgres_is_queued(self):
        self.execute()
        with patch.object(runner.EXECUTOR, "submit"):
            pg_run = runner.start_run("wph_stg_to_postgres", DAY)
            with self.assertRaises(runner.ActiveRunError):
                runner.start_run("wph_raw_to_stg", DAY, ["species"])
        self.assertEqual(pg_run["status"], "QUEUED")

    def test_gate_is_rechecked_when_downstream_executes(self):
        self.execute()
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run("wph_stg_to_postgres", DAY, ["dim_branch"])
        with db.connection() as conn:  # batch stops being verified after queueing
            conn.execute("update task_run set status='FAILED' where task_id='pets' and run_id like 'wph_raw_to_stg%'")
        runner._execute_run(queued["run_id"], "wph_stg_to_postgres", DAY, ["dim_branch"], None)
        run = db.row("select status,error_message from pipeline_run where run_id=?", (queued["run_id"],))
        self.assertEqual(run["status"], "FAILED")
        self.assertIn("no longer verified", run["error_message"])


if __name__ == "__main__":
    unittest.main()
