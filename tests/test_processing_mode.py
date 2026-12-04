"""Global processing mode: Incremental (skip verified unchanged files) vs Force Reprocess, captured per run."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db, portal
from app.pipeline import runner
from app.pipeline.processing_mode import FORCE, INCREMENTAL, get_processing_mode, set_processing_mode
from app.pipeline.registry import RAW_ENTITIES
from app.storage import LocalZoneStorage
from support import csv_text
from test_portal import request

DAY = "2026-11-08"


class ProcessingModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-mode-tests-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.stores = {zone: LocalZoneStorage(root / zone) for zone in ("raw", "stg", "mart")}
        for context in (patch.object(db, "DB_PATH", root / "operations.db"),
                        patch.object(runner, "storage_backend", side_effect=self.stores.__getitem__)):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()
        for entity in RAW_ENTITIES:
            self.stores["raw"].write_text(f"load_date={DAY}/{entity}.csv", csv_text(entity))

    def raw_run(self, tasks=None, parent=None):
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run(runner.RAW_DAG_ID, DAY, tasks, parent)
        return queued["run_id"]

    def execute(self, run_id, tasks=None, parent=None):
        runner._execute_run(run_id, runner.RAW_DAG_ID, DAY, tasks or list(RAW_ENTITIES), parent)
        return {t["task_id"]: t["status"] for t in db.rows("select task_id,status from task_run where run_id=?", (run_id,))}

    def meta(self, run_id):
        return json.loads(db.row("select metadata_json from pipeline_run where run_id=?", (run_id,))["metadata_json"])

    def stg(self):
        # STG rows carry lineage (writing run id, load time in UTC); mask it to compare the business data.
        mask = lambda text: re.sub(r"\d{4}-\d{2}-\d{2}T[\d:.]+\+00:00", "<loaded_at>",
                                   re.sub(r"wph_raw_to_stg__\d{4}-\d{2}-\d{2}__[0-9a-f]{8}", "<run>", text))
        return {e: mask(self.stores["stg"].read_text(f"load_date={DAY}/{e}.csv")) for e in RAW_ENTITIES}

    def test_default_incremental_then_force_reprocesses_everything_safely(self):
        self.assertEqual(get_processing_mode()["processing_mode"], INCREMENTAL)
        first = self.raw_run()
        self.assertEqual(set(self.execute(first).values()), {"SUCCESS"})
        second = self.raw_run()
        self.assertEqual(set(self.execute(second).values()), {"SKIPPED"})
        self.assertEqual(self.meta(second)["processing_mode"], INCREMENTAL)
        stg_before = self.stg()

        set_processing_mode(FORCE, "platform")
        forced = self.raw_run()
        self.assertEqual(set(self.execute(forced).values()), {"SUCCESS"})  # validated and written again
        meta = self.meta(forced)
        self.assertEqual(meta["processing_mode"], FORCE)
        self.assertEqual(meta["stg_batch"]["processing_mode"], FORCE)
        events = db.rows("""select e.metadata_json from task_event e join task_run t on t.task_run_id=e.task_run_id
                            where t.run_id=? and e.phase='CHECKSUM' and e.status='SUCCESS'""", (forced,))
        self.assertEqual(len(events), len(RAW_ENTITIES))
        self.assertTrue(all(json.loads(e["metadata_json"]).get("checksum_match_ignored") for e in events))
        self.assertEqual(self.stg(), stg_before)  # same data rewritten with new lineage; batch gate still verified
        self.assertTrue(runner.verify_stg_batch(DAY)["complete"])

    def test_force_still_validates_and_retry_is_selective(self):
        set_processing_mode(FORCE, "platform")
        self.stores["raw"].write_text(f"load_date={DAY}/species.csv", "wrong_header\n1\n")
        failed = self.raw_run()
        result = self.execute(failed)
        self.assertEqual(result["species"], "FAILED")  # Force never bypasses validation
        self.assertFalse(runner.verify_stg_batch(DAY)["complete"])
        self.stores["raw"].write_text(f"load_date={DAY}/species.csv", csv_text("species"))
        retry = self.raw_run(["species"], failed)
        self.assertEqual(self.execute(retry, ["species"], failed), {"species": "SUCCESS"})
        self.assertEqual(db.row("select count(*) n from task_run where run_id=?", (retry,))["n"], 1)
        self.assertTrue(runner.verify_stg_batch(DAY)["complete"])

    def test_mode_is_captured_at_queue_time_and_inherited_by_the_full_pipeline_child(self):
        queued = self.raw_run()
        set_processing_mode(FORCE, "platform")  # change after queueing
        self.assertEqual(self.meta(queued)["processing_mode"], INCREMENTAL)
        self.execute(queued)
        self.assertEqual(self.meta(queued)["stg_batch"]["processing_mode"], INCREMENTAL)

        with patch.object(runner.EXECUTOR, "submit"):
            parent = runner.start_run(runner.FULL_PIPELINE_ID, DAY)["run_id"]
        set_processing_mode(INCREMENTAL, "platform")  # changed again before the child is created
        with runner.START_LOCK:
            child = runner._queue_run(runner.RAW_DAG_ID, DAY, None, None, orchestrator_id=parent)["run_id"]
        self.assertEqual(self.meta(parent)["processing_mode"], FORCE)
        self.assertEqual(self.meta(child)["processing_mode"], FORCE)
        with self.assertRaises(ValueError):
            set_processing_mode("FAST", "platform")

    def full_child(self):
        with patch.object(runner.EXECUTOR, "submit"):
            parent = runner.start_run(runner.FULL_PIPELINE_ID, DAY)["run_id"]
        with runner.START_LOCK:
            child = runner._queue_run(runner.RAW_DAG_ID, DAY, None, None, orchestrator_id=parent)["run_id"]
        modes = self.meta(parent)["processing_mode"], self.meta(child)["processing_mode"]
        with db.connection() as conn:  # close the simulated runs so the next start is allowed
            conn.execute("update pipeline_run set status='FAILED' where run_id in (?,?)", (parent, child))
        return modes

    def test_apply_to_dags_scope_per_dag_and_child_inheritance(self):
        first = self.raw_run()
        self.execute(first)
        # Force applies to the full pipeline only: standalone RAW → STG stays Incremental (skips), the full pipeline
        # and its RAW → STG child are Force.
        setting = set_processing_mode(FORCE, "platform", ["wph_full_pipeline"])
        self.assertEqual(setting["apply_to_dags"], ["wph_full_pipeline"])
        self.assertEqual(setting["effective"], {"wph_full_pipeline": FORCE, "wph_raw_to_stg": INCREMENTAL,
                                                "wph_stg_to_postgres": INCREMENTAL, "wph_crm_daily_ops": INCREMENTAL})
        standalone = self.raw_run()
        self.assertEqual(self.meta(standalone)["processing_mode"], INCREMENTAL)
        self.assertEqual(set(self.execute(standalone).values()), {"SKIPPED"})
        self.assertEqual(self.full_child(), (FORCE, FORCE))
        # Force applies to standalone RAW → STG only: the full pipeline child inherits Incremental from its parent.
        set_processing_mode(FORCE, "platform", ["wph_raw_to_stg"])
        forced = self.raw_run()
        self.assertEqual(set(self.execute(forced).values()), {"SUCCESS"})
        self.assertEqual(self.full_child(), (INCREMENTAL, INCREMENTAL))
        # No DAG checked or Incremental selected: everything is Incremental; the scope is still persisted.
        self.assertEqual(set(set_processing_mode(FORCE, "platform", [])["effective"].values()), {INCREMENTAL})
        stored = set_processing_mode(INCREMENTAL, "platform", ["wph_raw_to_stg"])
        self.assertEqual((stored["processing_mode"], stored["apply_to_dags"]), (INCREMENTAL, ["wph_raw_to_stg"]))
        self.assertEqual(get_processing_mode()["apply_to_dags"], ["wph_raw_to_stg"])
        with self.assertRaises(ValueError):
            set_processing_mode(FORCE, "platform", ["wph_pet_model_score"])  # scoring is never in scope

    def test_all_four_dags_capture_their_mode_and_full_pipeline_children_inherit(self):
        setting = get_processing_mode()
        self.assertEqual(setting["affected_dags"], ["wph_full_pipeline", "wph_raw_to_stg", "wph_stg_to_postgres", "wph_crm_daily_ops"])
        self.assertEqual(setting["apply_to_dags"], setting["affected_dags"])  # default scope: all four
        complete = {"complete": True, "problems": []}
        set_processing_mode(FORCE, "platform", ["wph_stg_to_postgres"])
        with patch.object(runner.EXECUTOR, "submit"), patch.object(runner, "verify_stg_batch", return_value=complete):
            pg = runner.start_run("wph_stg_to_postgres", DAY)["run_id"]
            with db.connection() as conn:
                conn.execute("update pipeline_run set status='FAILED' where run_id=?", (pg,))
            ops = runner.start_run(runner.OPS_ID, DAY)["run_id"]
            with db.connection() as conn:
                conn.execute("update pipeline_run set status='FAILED' where run_id=?", (ops,))
        self.assertEqual((self.meta(pg)["processing_mode"], self.meta(ops)["processing_mode"]), (FORCE, INCREMENTAL))
        # Full pipeline checked: every child inherits Force even though the children themselves are unchecked.
        set_processing_mode(FORCE, "platform", ["wph_full_pipeline"])
        with patch.object(runner.EXECUTOR, "submit"), patch.object(runner, "verify_stg_batch", return_value=complete):
            parent = runner.start_run(runner.FULL_PIPELINE_ID, DAY)["run_id"]
            children = []
            for dag in runner.FULL_PIPELINE_STEPS:
                with runner.START_LOCK:
                    child = runner._queue_run(dag, DAY, None, None, orchestrator_id=parent)["run_id"]
                children.append(self.meta(child)["processing_mode"])
                with db.connection() as conn:
                    conn.execute("update pipeline_run set status='FAILED' where run_id=?", (child,))
        self.assertEqual(children, [FORCE, FORCE, FORCE])
        # The scoring DAG never records a processing mode.
        self.assertNotIn(runner.SCORE_ID, setting["affected_dags"])

    async def test_only_the_platform_role_can_change_settings(self):
        with patch.object(portal, "session", side_effect=lambda req: (req.headers.get("cookie"), req.headers.get("cookie"))):
            from app.main import app
            for role, expected in (("business", 403), ("crm", 403), ("platform", 200)):
                status, _ = await request(app, "/api/settings", "PUT", cookie=role, payload={"processing_mode": FORCE})
                self.assertEqual(status, expected, role)
            status, body = await request(app, "/api/settings", cookie="crm", include_body=True)
            self.assertEqual(status, 403)
        self.assertEqual(get_processing_mode()["updated_by"], "platform")


if __name__ == "__main__":
    unittest.main()


class ForceBehaviourUnitTests(unittest.TestCase):
    """PostgreSQL row merge and CRM queue publication under both modes (no live database needed)."""

    def test_postgres_merge_force_reupserts_unchanged_rows_but_never_older_data(self):
        from app.pipeline.postgres_daily import merge_daily
        from support import valid_row
        row = valid_row("branches")
        from app.pipeline.tasks import stg_to_dwh as loader
        built = loader._build("dim_branch", "2026-11-08", {"branches": [row]})
        previous = {"as_of_date": "2026-11-08"}
        _, accepted, _, ignored = merge_daily("dim_branch", built, built, previous, {}, "2026-11-08")
        self.assertEqual((len(accepted), ignored), (0, 0))  # incremental: identical row not rewritten
        _, accepted, _, ignored = merge_daily("dim_branch", built, built, previous, {}, "2026-11-08", force=True)
        self.assertEqual((len(accepted), ignored), (1, 0))  # force: re-upserted by key
        _, accepted, _, ignored = merge_daily("dim_branch", built, built, {"as_of_date": "2026-11-09"}, {}, "2026-11-08", force=True)
        self.assertEqual((len(accepted), ignored), (0, 1))  # an older load never overwrites newer data, even forced

    def test_crm_queue_force_republishes_identical_queue_and_keeps_window_checks(self):
        from app.pipeline.tasks.crm_daily_ops import publish_queue
        manifest = {"snapshot_id": "s1", "score_as_of_date": "2026-10-31"}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            self.assertTrue(publish_queue(root, manifest, "2026-11-02", {"PET_00001": "2026-11-01"}))
            first = json.loads((root / "queue.json").read_text())
            self.assertFalse(publish_queue(root, manifest, "2026-11-02", {"PET_00001": "2026-11-01"}))
            self.assertTrue(publish_queue(root, manifest, "2026-11-02", {"PET_00001": "2026-11-01"}, force=True))
            second = json.loads((root / "queue.json").read_text())
            self.assertEqual({k: second[k] for k in ("snapshot_id", "queue_as_of_date", "returned")},
                             {k: first[k] for k in ("snapshot_id", "queue_as_of_date", "returned")})
            self.assertGreaterEqual(second["queue_updated_at"], first["queue_updated_at"])
            with self.assertRaises(ValueError):  # never replace a newer queue, even forced
                publish_queue(root, manifest, "2026-11-01", {}, force=True)
            with self.assertRaises(ValueError):  # window checks unchanged
                publish_queue(root, manifest, "2026-11-02", {"PET_00002": "2026-11-03"}, force=True)
