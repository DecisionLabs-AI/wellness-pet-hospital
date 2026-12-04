"""CRM queue publication and role regression tests (no live database)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI

from app import portal
from app.pipeline.tasks.crm_daily_ops import publish_queue, queue_for, run
from test_portal import request


class CrmQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_and_staff_review_survive_refresh_and_role_isolation(self):
        manifest = {"snapshot_id": "s1", "run_id": "s1", "as_of_date": "2026-10-31",
                    "score_as_of_date": "2026-10-31", "scored_at": "2026-11-01T00:00:00Z",
                    "model_version": "Random Forest V4", "branch_id": 1, "branch_name": "Sukhumvit"}
        frame = pd.DataFrame([
            dict(anonymous_pet_id=pet, priority_group=priority, predicted_personalized_nonreturn_risk=risk,
                 total_historical_revenue=value, last_qualifying_visit_date="2026-10-01",
                 personalized_threshold_days=60, days_since_last_visit_at_anchor=30,
                 is_high_risk=risk > .7, is_high_value=value > 13625)
            for pet, priority, risk, value in [("PET_00001", "P1", .9, 15000), ("PET_00002", "P4", .1, 20)]
        ])
        original = frame.copy()
        app = FastAPI()
        portal.install_portal(app)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            reviews = root / "review.db"
            with sqlite3.connect(reviews) as conn:
                conn.execute(portal.REVIEW_DDL)
                conn.execute("INSERT INTO crm_review VALUES (?,?,?,?,?,?)",
                             ("PET_00001", "Pending", "Preserve staff note", "s0", "staff", "2026-10-01"))

            self.assertTrue(publish_queue(root, manifest, "2026-11-02", {"PET_00001": "2026-11-01"}))
            stored = (root / "queue.json").read_bytes()
            self.assertFalse(publish_queue(root, manifest, "2026-11-02", {"PET_00001": "2026-11-01"}))
            with self.assertRaises(ValueError):
                publish_queue(root, manifest, "2026-11-02", {"PET_00002": "2026-11-03"})
            self.assertEqual(stored, (root / "queue.json").read_bytes())
            self.assertIsNone(queue_for({**manifest, "snapshot_id": "s2"}, root))

            with patch.object(portal, "session", side_effect=lambda req: (req.headers.get("cookie"), req.headers.get("cookie"))), \
                 patch.object(portal, "crm_data", return_value=(frame, pd.DataFrame(), manifest)), \
                 patch.object(portal, "review_connection", side_effect=lambda: self.review_conn(reviews)), \
                 patch("app.pipeline.tasks.crm_daily_ops.crm_root", return_value=root), \
                 patch("app.management.metrics", return_value={"selected_branch": {"branch_id": 1}}):
                status, body = await request(app, "/api/crm", cookie="crm", include_body=True)
                self.assertEqual(status, 200)
                crm = json.loads(body)
                first, second = crm["pets"]
                self.assertEqual((first["priority_group"], first["returned_on"], first["is_actionable"]), ("P1", "2026-11-01", False))
                self.assertTrue(second["is_actionable"])
                self.assertEqual(crm["reviews"]["PET_00001"]["note"], "Preserve staff note")
                status, body = await request(app, "/api/management", cookie="business", include_body=True)
                self.assertEqual(status, 200)
                scoring = json.loads(body)["crm_scoring"]
                self.assertEqual(scoring["original"]["priorities"]["P1"], 1)
                self.assertEqual(scoring["actionable"]["priorities"]["P1"], 0)
                self.assertEqual(scoring["actionable"]["historical_value"], 20)
                self.assertNotIn(b"PET_00001", body)
                self.assertNotIn(b"Preserve staff note", body)
                self.assertEqual((await request(app, "/api/crm", cookie="business"))[0], 403)
                self.assertEqual((await request(app, "/api/management", cookie="crm"))[0], 403)
            pd.testing.assert_frame_equal(frame, original)

    def test_daily_run_requires_verified_coverage_and_scopes_return_query(self):
        manifest = {"snapshot_id": "s1", "source_destination": "postgres", "branch_id": 1,
                    "branch_name": "Sukhumvit", "score_as_of_date": "2026-10-31"}
        frame = pd.DataFrame({"pet_key": [1, 2]})
        report = {"reconciliation_status": "PASSED", "source_dates": ["2026-11-02"]}
        warehouse = SimpleNamespace(reports=lambda _: {"fct_visits": report, "dim_date": report}, table=lambda name: name)
        conn = Mock()
        conn.execute.return_value = [{"pet_key": 1, "returned_on": date(2026, 11, 1)}]
        with tempfile.TemporaryDirectory() as work, \
             patch("app.pipeline.tasks.crm_daily_ops.crm_root", return_value=Path(work)), \
             patch("app.pipeline.tasks.crm_daily_ops.PostgresWarehouse", return_value=warehouse), \
             patch("app.pipeline.tasks.crm_daily_ops.connect", return_value=nullcontext(conn)), \
             patch("dashboard.data_loader.load_published_snapshot", return_value=(frame, None, manifest)):
            with self.assertRaisesRegex(ValueError, "incomplete verified coverage"):
                run("2026-11-02")
            self.assertFalse((Path(work) / "queue.json").exists())
            report["source_dates"].append("2026-11-01")
            result = run("2026-11-02")
            sql, params = conn.execute.call_args.args
            self.assertIn("visit_status='COMPLETED'", sql)
            self.assertIn("v.branch_key=%s", sql)
            self.assertEqual(params, (date(2026, 10, 31), date(2026, 11, 2), 1, [1, 2]))
            self.assertEqual((result["actionable_pets"], result["returned_pets"]), (1, 1))
            self.assertEqual(run("2026-11-02")["status"], "SKIPPED")

    @staticmethod
    def review_conn(path):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn
