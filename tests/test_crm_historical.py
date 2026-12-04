"""CRM Daily Ops: execution vs publication. Historical dates succeed without replacing a newer active queue."""

import json
import tempfile
import unittest
from contextlib import nullcontext
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from app.pipeline.tasks import crm_daily_ops
from app.pipeline.tasks.crm_daily_ops import publish_queue, run

ACTIVE = {"snapshot_id": "active", "source_destination": "postgres", "branch_id": 1, "branch_name": "Sukhumvit",
          "score_as_of_date": "2026-11-10"}


def days(start, end):
    d, out = date.fromisoformat(start), []
    while d.isoformat() <= end:
        out.append(d.isoformat()); d += timedelta(days=1)
    return out


class CrmHistoricalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        report = {"reconciliation_status": "PASSED", "source_dates": days("2026-11-01", "2026-11-26")}
        warehouse = SimpleNamespace(reports=lambda _: {"fct_visits": report, "dim_date": report}, table=lambda name: name)
        self.conn = Mock()
        self.returns = {"2026-11-12": [{"pet_key": 1, "returned_on": date(2026, 11, 12)}]}
        self.conn.execute.side_effect = lambda sql, params=None: (
            [] if params is None else [r for r in self.returns.get("2026-11-12", []) if r["returned_on"] <= params[1]])
        frame = pd.DataFrame({"pet_key": [1, 2]})
        for context in (patch.object(crm_daily_ops, "crm_root", return_value=self.root),
                        patch.object(crm_daily_ops, "PostgresWarehouse", return_value=warehouse),
                        patch.object(crm_daily_ops, "connect", return_value=nullcontext(self.conn)),
                        patch("dashboard.data_loader.load_published_snapshot", return_value=(frame, None, ACTIVE))):
            context.start()
            self.addCleanup(context.stop)

    def active(self):
        return (self.root / "queue.json").read_bytes()

    def test_newer_then_historical_then_same_date_in_both_modes(self):
        for force in (False, True):
            with self.subTest(force=force):
                (self.root / "queue.json").unlink(missing_ok=True)
                newest = run("2026-11-26", force=force)
                self.assertEqual((newest["status"], newest["publication_status"]), ("SUCCESS", "PUBLISHED"))
                before = self.active()

                historical = run("2026-11-25", force=force)  # older than the active queue
                self.assertEqual(historical["status"], "SUCCESS")
                self.assertEqual(historical["publication_status"], "NOT_PUBLISHED_NEWER_ACTIVE")
                self.assertEqual(historical["publication"], "Not published — newer active queue preserved")
                self.assertIn("Execution SUCCESS", historical["message"])
                self.assertEqual(self.active(), before, "active queue never overwritten by older data")
                saved = json.loads((self.root / "queue_history" / "active" / "2026-11-25.json").read_text())
                self.assertEqual((saved["queue_as_of_date"], saved["returned"]), ("2026-11-25", {"PET_00001": "2026-11-12"}))

                again = run("2026-11-25", force=force)  # repeated historical run: still never published
                self.assertEqual((again["status"], again["publication_status"]), ("SUCCESS", "NOT_PUBLISHED_NEWER_ACTIVE"))
                self.assertEqual(self.active(), before)

                same = run("2026-11-26", force=force)  # same date as the active queue
                if force:
                    self.assertEqual((same["status"], same["publication_status"]), ("SUCCESS", "PUBLISHED"))
                else:
                    self.assertEqual((same["status"], same["publication_status"]), ("SKIPPED", "UNCHANGED"))
                    self.assertEqual(self.active(), before)


    def test_newer_date_replaces_older_active_queue(self):
        run("2026-11-20")
        result = run("2026-11-24")
        self.assertEqual(result["publication_status"], "PUBLISHED")
        self.assertEqual(json.loads(self.active())["queue_as_of_date"], "2026-11-24")

    def test_date_before_active_cutoff_uses_a_verified_historical_snapshot_and_is_never_published(self):
        run("2026-11-26")
        before = self.active()
        old = {**ACTIVE, "snapshot_id": "old", "run_id": "old", "score_as_of_date": "2026-11-05", "status": "VERIFIED"}
        (self.root / "runs" / "old").mkdir(parents=True)
        (self.root / "runs" / "old" / "manifest.json").write_text(json.dumps(old))
        with patch("dashboard.data_loader.load_verified_snapshot", return_value=(pd.DataFrame({"pet_key": [1]}), None, old)) as verify:
            result = run("2026-11-08")
        self.assertEqual(verify.call_args.args[1]["run_id"], "old")  # integrity re-checked by the snapshot loader
        self.assertEqual((result["status"], result["publication_status"]), ("SUCCESS", "NOT_PUBLISHED_HISTORICAL_SNAPSHOT"))
        self.assertFalse(result["active_snapshot"])
        self.assertEqual(self.active(), before)
        self.assertTrue((self.root / "queue_history" / "old" / "2026-11-08.json").exists())
        with self.assertRaisesRegex(ValueError, "No verified scoring snapshot covers 2026-11-02"):
            run("2026-11-02")

    def test_publish_queue_guard_still_refuses_older_data(self):
        publish_queue(self.root, ACTIVE, "2026-11-26", {})
        with self.assertRaisesRegex(ValueError, "Cannot replace a newer CRM queue"):
            publish_queue(self.root, ACTIVE, "2026-11-25", {}, force=True)


if __name__ == "__main__":
    unittest.main()
