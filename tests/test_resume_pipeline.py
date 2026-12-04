"""Resume a failed wph_full_pipeline after a child RAW → STG retry (isolated SQLite audit DB and local zones).

RAW → STG runs for real against local folders. The PostgreSQL and CRM Daily Ops children are simulated here (their
own tests cover them); the real end-to-end check is scripts/e2e_resume_pipeline.py against a local PostgreSQL.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.pipeline import runner
from app.pipeline.registry import RAW_ENTITIES
from app.storage import LocalZoneStorage
from support import csv_text

DAY = "2026-11-08"
FULL, RAW, PG, OPS = runner.FULL_PIPELINE_ID, runner.RAW_DAG_ID, "wph_stg_to_postgres", runner.OPS_ID


class ResumePipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-resume-tests-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.stores = {zone: LocalZoneStorage(root / zone) for zone in ("raw", "stg", "mart")}
        for context in (patch.object(db, "DB_PATH", root / "operations.db"),
                        patch.object(runner, "storage_backend", side_effect=self.stores.__getitem__)):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()
        self.children = []
        self.child_fail = set()

    def raw(self, entity):
        self.stores["raw"].write_text(f"load_date={DAY}/{entity}.csv", csv_text(entity))

    def fake_children(self):
        """Run RAW → STG for real; simulate PostgreSQL / CRM Daily Ops children (after their real queue gates)."""
        real = runner._execute_run

        def execute(run_id, dag_id, load_date, tasks, parent):
            if dag_id in (FULL, RAW):
                return real(run_id, dag_id, load_date, tasks, parent)
            self.children.append(dag_id)
            with db.connection() as conn:
                failed = dag_id in self.child_fail
                conn.execute("update pipeline_run set status=?,finished_at=?,error_message=? where run_id=?",
                             ("FAILED" if failed else "SUCCESS", db.utc_now(), "simulated failure" if failed else None, run_id))
                conn.execute("update task_run set status=?,finished_at=? where run_id=?",
                             ("FAILED" if failed else "SUCCESS", db.utc_now(), run_id))
        return patch.object(runner, "_execute_run", side_effect=execute)

    def full_run(self):
        with patch.object(runner.EXECUTOR, "submit") as submit:
            queued = runner.start_run(FULL, DAY)
        with self.fake_children():
            runner._execute_run(*submit.call_args.args[1:])
        return queued["run_id"]

    def resume(self, run_id):
        with patch.object(runner.EXECUTOR, "submit") as submit:
            queued = runner.resume_full_pipeline(run_id)
        with self.fake_children():
            runner._execute_run(*submit.call_args.args[1:])
        return queued["run_id"]

    def tasks(self, run_id):
        return {t["task_id"]: t for t in db.rows("select * from task_run where run_id=?", (run_id,))}

    def test_failure_child_retry_resume_downstream_success(self):
        for entity in RAW_ENTITIES:
            if entity != "visits":
                self.raw(entity)
        failed = self.full_run()
        original = db.row("select * from pipeline_run where run_id=?", (failed,))
        steps = self.tasks(failed)
        self.assertEqual(original["status"], "FAILED")
        self.assertEqual([steps[s]["status"] for s in runner.FULL_PIPELINE_STEPS], ["FAILED", "BLOCKED", "BLOCKED"])
        self.assertEqual(self.children, [])

        # Before recovery: not resumable, no run is created.
        plan = runner.resume_plan(failed)
        self.assertFalse(plan["resumable"])
        self.assertIn("visits: FAILED", " ".join(plan["reasons"]))
        # The audit log already shows a failed file: answered without reading any file from storage.
        self.assertFalse(plan["stg_batch"]["storage_checked"])
        with patch.object(runner, "verified_content", side_effect=AssertionError("storage read")):
            self.assertFalse(runner.resume_plan(failed)["resumable"])
        with self.assertRaises(ValueError):
            runner.resume_full_pipeline(failed)
        self.assertEqual(db.row("select count(*) n from pipeline_run where dag_id=?", (FULL,))["n"], 1)

        # Child retry of the failed RAW → STG run (existing "Retry failed" behaviour).
        self.raw("visits")
        child = steps[RAW]["target_path"]
        retry_tasks = [t["task_id"] for t in db.rows("select task_id from task_run where run_id=? and status in ('FAILED','BLOCKED')", (child,))]
        with patch.object(runner.EXECUTOR, "submit"):
            retry = runner.start_run(RAW, DAY, retry_tasks, child)["run_id"]
        runner._execute_run(retry, RAW, DAY, retry_tasks, child)
        self.assertEqual(db.row("select status from pipeline_run where run_id=?", (retry,))["status"], "SUCCESS")
        self.assertEqual(db.row("select status from pipeline_run where run_id=?", (failed,))["status"], "FAILED")

        plan = runner.resume_plan(failed)
        self.assertTrue(plan["resumable"], plan["reasons"])
        self.assertEqual(plan["failed_step"], RAW)
        self.assertEqual([r["run_id"] for r in plan["recovery_runs"]], [retry])
        self.assertEqual([(s["step"], s["action"]) for s in plan["stages"]], [(RAW, "REUSE"), (PG, "RUN"), (OPS, "RUN")])
        self.assertEqual({k: plan["stg_batch"][k] for k in ("complete", "problems", "verified_files", "required_files", "storage_checked")},
                         {"complete": True, "problems": [], "verified_files": 18, "required_files": 18, "storage_checked": True})

        stg_before = {e: self.stores["stg"].read_text(f"load_date={DAY}/{e}.csv") for e in RAW_ENTITIES}
        resumed = self.resume(failed)
        run = db.row("select * from pipeline_run where run_id=?", (resumed,))
        self.assertEqual(run["status"], "SUCCESS", run["error_message"])
        self.assertEqual(run["parent_run_id"], failed)
        meta = json.loads(run["metadata_json"])
        self.assertEqual(meta["resume_of"], failed)
        self.assertEqual(meta["recovery_runs"], [retry])
        new = self.tasks(resumed)
        self.assertEqual(new[RAW]["status"], "SKIPPED")
        self.assertIn("STG batch verified at resume (18/18", new[RAW]["message"])
        self.assertEqual(new[RAW]["target_path"], retry)
        self.assertEqual([new[PG]["status"], new[OPS]["status"]], ["SUCCESS", "SUCCESS"])
        self.assertEqual(new[PG]["attempt"], 2)
        self.assertEqual(self.children, [PG, OPS])  # in order; never wph_pet_model_score
        self.assertEqual(stg_before, {e: self.stores["stg"].read_text(f"load_date={DAY}/{e}.csv") for e in RAW_ENTITIES})
        self.assertEqual(db.row("select count(*) n from pipeline_run where dag_id=? and load_date=?", (RAW, DAY))["n"], 2)

        # The failed run and its history are preserved unchanged.
        self.assertEqual(dict(db.row("select * from pipeline_run where run_id=?", (failed,))), dict(original))
        self.assertEqual({k: v["status"] for k, v in self.tasks(failed).items()}, {k: v["status"] for k, v in steps.items()})

        # No duplicate resume: the failed run is no longer the newest; a successful run is not resumable.
        with self.assertRaises(ValueError):
            runner.resume_full_pipeline(failed)
        self.assertFalse(runner.resume_plan(resumed)["resumable"])
        self.assertEqual(db.row("select count(*) n from pipeline_run where parent_run_id=?", (failed,))["n"], 1)

    def test_resume_refused_while_busy_or_when_raw_changed(self):
        for entity in RAW_ENTITIES:
            self.raw(entity)
        self.child_fail = {OPS}
        failed = self.full_run()
        self.assertEqual([self.tasks(failed)[s]["status"] for s in runner.FULL_PIPELINE_STEPS], ["SUCCESS", "SUCCESS", "FAILED"])
        plan = runner.resume_plan(failed)
        # RAW and PostgreSQL completed and STG has not changed since the load: only CRM Daily Ops runs.
        self.assertEqual([s["action"] for s in plan["stages"]], ["REUSE", "REUSE", "RUN"])

        with db.connection() as conn:
            conn.execute("insert into pipeline_run(run_id,batch_id,dag_id,load_date,status,started_at) values('busy','busy',?,?,'RUNNING',?)",
                         (PG, "2026-11-09", db.utc_now()))  # any warehouse load blocks a resume
        with self.assertRaises(runner.ActiveRunError):
            runner.resume_full_pipeline(failed)
        with db.connection() as conn:
            conn.execute("update pipeline_run set status='FAILED' where run_id='busy'")

        self.stores["raw"].write_text(f"load_date={DAY}/species.csv", csv_text("species", []))
        plan = runner.resume_plan(failed)
        self.assertFalse(plan["resumable"])
        self.assertIn("species: RAW missing or changed", " ".join(plan["reasons"]))

    def test_stg_reloaded_after_postgres_forces_postgres_rerun(self):
        for entity in RAW_ENTITIES:
            self.raw(entity)
        self.child_fail = {OPS}
        failed = self.full_run()
        with patch.object(runner.EXECUTOR, "submit"):
            rerun = runner.start_run(RAW, DAY, ["species"])["run_id"]
        self.stores["raw"].write_text(f"load_date={DAY}/species.csv", csv_text("species") + csv_text("species").splitlines()[1].replace("1,", "2,", 1) + "\n")
        runner._execute_run(rerun, RAW, DAY, ["species"], None)
        plan = runner.resume_plan(failed)
        self.assertEqual([s["action"] for s in plan["stages"]], ["REUSE", "RUN", "RUN"])
        self.child_fail = set()
        self.children = []
        resumed = self.resume(failed)
        self.assertEqual(db.row("select status from pipeline_run where run_id=?", (resumed,))["status"], "SUCCESS")
        self.assertEqual(self.children, [PG, OPS])


if __name__ == "__main__":
    unittest.main()
