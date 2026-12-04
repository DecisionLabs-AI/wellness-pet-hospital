"""SLA evaluation with a disposable audit DB, injected storage metadata and a fixed clock (Asia/Bangkok)."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import db, sla
from app.config import settings
from app.pipeline.registry import MART_TASKS, OPS_ID, RAW_ENTITIES

BKK = ZoneInfo("Asia/Bangkok")
LOAD = "2026-11-12"          # delivery date 2026-11-13: 08:00 / 08:15 / 08:30


def at(hhmm, day="2026-11-13"):
    return datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=BKK)


class FakeRaw:
    def __init__(self, files=None, error=None):
        self.files, self.error = files or {}, error

    def partition_files(self, load_date):
        if self.error:
            raise self.error
        return self.files


def delivered(arrival=None, skip=(), size=10):
    return {f"{e}.csv": {"arrival_at": arrival.isoformat() if arrival else None,
                         "arrival_basis": "Google Drive createdTime" if arrival else None,
                         "modified_at": None, "size": size, "usable": True} for e in RAW_ENTITIES if e not in skip}


class SlaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-sla-tests-")
        self.addCleanup(temporary.cleanup)
        for context in (patch.object(db, "DB_PATH", Path(temporary.name) / "operations.db"),
                        patch.object(settings, "timezone", "Asia/Bangkok")):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()
        self.run_number = 0

    def check(self, now, raw, record=True, **kwargs):
        result = sla.evaluate(LOAD, now=now, record=record, raw_store=raw, **kwargs)
        return {card["key"]: card for card in result["slas"]}, result

    def add_run(self, dag, finished, status="SUCCESS", recon="PASSED", tasks=(), task_status="SUCCESS"):
        self.run_number += 1
        run_id = f"{dag}__{LOAD}__{self.run_number}"
        stamp = finished.astimezone(ZoneInfo("UTC")).isoformat()
        with db.connection() as conn:
            conn.execute("insert into pipeline_run(run_id,batch_id,dag_id,load_date,status,started_at,finished_at,reconciliation_status) "
                         "values(?,?,?,?,?,?,?,?)", (run_id, run_id, dag, LOAD, status, stamp, stamp, recon))
            for task in tasks:
                conn.execute("insert into task_run(task_run_id,run_id,task_id,status,started_at,finished_at) values(?,?,?,?,?,?)",
                             (f"{run_id}__{task}", run_id, task, task_status, stamp, stamp))

    def test_targets_follow_t_minus_1_and_configuration(self):
        due = sla.targets(LOAD)
        self.assertEqual([due[k].isoformat() for k in ("source_delivery", "data_availability", "crm_availability")],
                         ["2026-11-13T08:00:00+07:00", "2026-11-13T08:15:00+07:00", "2026-11-13T08:30:00+07:00"])
        with patch.object(settings, "sla_source_delivery_time", "07:30"), patch.object(settings, "sla_delivery_offset_days", 2):
            self.assertEqual(sla.targets(LOAD)["source_delivery"].isoformat(), "2026-11-14T07:30:00+07:00")

    def test_on_time_delivery_and_downstream_pending_before_their_deadlines(self):
        cards, result = self.check(at("07:50"), FakeRaw(delivered(at("07:30"))))
        self.assertEqual(cards["source_delivery"]["status"], "ON TIME")
        self.assertEqual(cards["source_delivery"]["completed_at"], at("07:30").isoformat())
        self.assertEqual(result["sources"]["present"], 18)
        self.assertEqual(cards["data_availability"]["status"], "PENDING")
        self.assertEqual(cards["crm_availability"]["status"], "PENDING")

    def test_missing_files_pending_before_and_breached_after_deadline(self):
        raw = FakeRaw(delivered(at("07:30"), skip=("visits", "pets")))
        cards, _ = self.check(at("07:45"), raw)
        self.assertEqual(cards["source_delivery"]["status"], "PENDING")
        self.assertIn("16/18", cards["source_delivery"]["detail"])
        self.assertIn("visits.csv", cards["source_delivery"]["detail"])
        cards, result = self.check(at("08:30"), raw)
        self.assertEqual(cards["source_delivery"]["status"], "BREACHED")
        self.assertEqual(cards["source_delivery"]["delay_seconds"], 1800)
        self.assertTrue(cards["source_delivery"]["delay_is_minimum"])
        missing = {f["entity"]: f["status"] for f in result["sources"]["files"] if not f["present"]}
        self.assertEqual(missing, {"pets": "BREACHED", "visits": "BREACHED"})

    def test_late_recovery_preserves_the_breach_without_fabricating_arrival(self):
        self.check(at("08:30"), FakeRaw(delivered(at("07:30"), skip=("visits",))))
        recovered = delivered(at("07:30"))
        recovered["visits.csv"] |= {"arrival_at": None, "arrival_basis": None}   # no storage arrival time
        cards, result = self.check(at("09:10"), FakeRaw(recovered))
        source = cards["source_delivery"]
        self.assertEqual(source["status"], "LATE")
        self.assertIsNone(source["completed_at"], "arrival time is never invented")
        self.assertEqual(source["delay_seconds"], 1800)
        self.assertTrue(source["delay_is_minimum"])
        visits = next(f for f in result["sources"]["files"] if f["entity"] == "visits")
        self.assertEqual((visits["status"], visits["arrival_at"]), ("LATE", None))
        self.assertEqual(visits["last_missing_at"], at("08:30").isoformat())
        self.assertEqual(visits["first_seen_at"], at("09:10").isoformat())
        # With a real arrival time, lateness is exact.
        late = delivered(at("07:30"))
        late["visits.csv"]["arrival_at"] = at("08:40").isoformat()
        cards, _ = self.check(at("09:20"), FakeRaw(late))
        self.assertEqual((cards["source_delivery"]["status"], cards["source_delivery"]["delay_seconds"]), ("LATE", 2400))
        self.assertEqual(cards["source_delivery"]["completed_at"], at("08:40").isoformat())

    def test_failed_or_partial_dwh_batches_are_not_available(self):
        raw = FakeRaw(delivered(at("07:30")))
        self.add_run("wph_stg_to_postgres", at("08:05"), status="FAILED", recon="FAILED", tasks=MART_TASKS, task_status="FAILED")
        self.add_run("wph_stg_to_postgres", at("08:06"), tasks=MART_TASKS[:3])   # only 3 of 9 tables
        cards, _ = self.check(at("08:30"), raw, warehouse_reports=lambda: {})
        dwh = cards["data_availability"]
        self.assertEqual(dwh["status"], "BREACHED")
        self.assertIn("3/9 tables", dwh["detail"])
        self.assertEqual(dwh["cause"], "Pipeline delay", "source was on time")
        self.add_run("wph_stg_to_postgres", at("09:00"), tasks=MART_TASKS[3:])     # recovery: remaining 6 tables
        cards, _ = self.check(at("09:05"), raw)
        dwh = cards["data_availability"]
        self.assertEqual((dwh["status"], dwh["completed_at"], dwh["delay_seconds"]), ("LATE", at("09:00").isoformat(), 2700))

    def test_unknown_historical_timestamps_stay_unknown(self):
        cards, result = self.check(at("10:00", day="2026-11-20"), FakeRaw(delivered(None)))
        source = cards["source_delivery"]
        self.assertEqual(source["status"], "UNKNOWN")
        self.assertIsNone(source["completed_at"])
        self.assertIsNone(source["delay_seconds"])
        self.assertTrue(all(f["arrival_at"] is None for f in result["sources"]["files"]))
        self.assertEqual(source["observed_by"], at("10:00", day="2026-11-20").isoformat(), "observation time, labelled as such")

    def test_observed_before_deadline_proves_on_time_even_without_arrival_metadata(self):
        self.check(at("07:40"), FakeRaw(delivered(None)))
        cards, _ = self.check(at("12:00"), FakeRaw(delivered(None)))
        self.assertEqual((cards["source_delivery"]["status"], cards["source_delivery"]["completed_at"]), ("ON TIME", None))

    def test_source_delay_is_distinguished_from_pipeline_delay(self):
        self.add_run("wph_stg_to_postgres", at("09:10"), tasks=MART_TASKS)
        cards, _ = self.check(at("09:30"), FakeRaw(delivered(at("09:00"))))
        self.assertEqual(cards["data_availability"]["cause"], "Source delay")
        self.assertEqual(cards["data_availability"]["processing_seconds"], 600)
        with db.connection() as conn:
            for table in ("task_run", "pipeline_run"):
                conn.execute(f"delete from {table}")
        self.add_run("wph_stg_to_postgres", at("09:40"), tasks=MART_TASKS)
        cards, _ = self.check(at("09:50"), FakeRaw(delivered(at("09:00"))))
        self.assertEqual(cards["data_availability"]["cause"], "Source delay + pipeline delay")
        cards, _ = self.check(at("09:50"), FakeRaw(delivered(at("07:00"))))
        self.assertEqual(cards["data_availability"]["cause"], "Pipeline delay")

    def test_crm_queue_from_verified_ops_run_and_published_queue_fallback(self):
        raw = FakeRaw(delivered(at("07:30")))
        self.add_run(OPS_ID, at("08:25"), tasks=("refresh_actionable_queue",))
        cards, _ = self.check(at("08:40"), raw)
        self.assertEqual((cards["crm_availability"]["status"], cards["crm_availability"]["completed_at"]), ("ON TIME", at("08:25").isoformat()))
        with db.connection() as conn:
            for table in ("task_run", "pipeline_run", "sla_observation"):
                conn.execute(f"delete from {table}")
        queue = {"queue_as_of_date": LOAD, "queue_updated_at": at("08:20").isoformat()}
        cards, _ = self.check(at("12:00"), raw, queue_reader=lambda: queue)
        self.assertEqual((cards["crm_availability"]["status"], cards["crm_availability"]["completed_at"]), ("ON TIME", None))
        queue["queue_updated_at"] = at("11:00").isoformat()
        with db.connection() as conn:
            conn.execute("delete from sla_observation")
        cards, _ = self.check(at("12:00"), raw, queue_reader=lambda: queue)
        self.assertEqual(cards["crm_availability"]["status"], "UNKNOWN")

    def test_failed_ops_run_is_not_a_published_queue(self):
        self.add_run(OPS_ID, at("08:20"), status="FAILED", recon="FAILED", tasks=("refresh_actionable_queue",), task_status="FAILED")
        cards, _ = self.check(at("08:45"), FakeRaw(delivered(at("07:30"))), queue_reader=lambda: None)
        self.assertEqual(cards["crm_availability"]["status"], "BREACHED")
        self.assertIn("latest attempt FAILED", cards["crm_availability"]["detail"])

    def test_replaced_file_is_not_treated_as_a_late_first_delivery(self):
        """A file re-uploaded after the pipeline already read it keeps no fake arrival time."""
        self.add_run("wph_raw_to_stg", at("07:50"), tasks=("visits",))
        with db.connection() as conn:
            conn.execute("insert into task_event(task_run_id,phase,status,occurred_at) values(?,?,?,?)",
                         (f"wph_raw_to_stg__{LOAD}__1__visits", "READ_SOURCE", "SUCCESS", at("07:50").isoformat()))
        files = delivered(at("07:30"))
        files["visits.csv"]["arrival_at"] = at("11:06", day="2026-11-26").isoformat()   # replacement object
        cards, result = self.check(at("12:00", day="2026-11-26"), FakeRaw(files))
        visits = next(f for f in result["sources"]["files"] if f["entity"] == "visits")
        self.assertIsNone(visits["arrival_at"])
        self.assertEqual(visits["replaced_at"], at("11:06", day="2026-11-26").isoformat())
        self.assertEqual(visits["status"], "ON TIME", "the pipeline read it at 07:50, before the 08:00 deadline")
        self.assertEqual(cards["source_delivery"]["status"], "ON TIME")
        self.assertIn("1 replaced after first delivery", cards["source_delivery"]["detail"])

    def test_storage_error_is_unknown_not_missing(self):
        cards, result = self.check(at("09:00"), FakeRaw(error=TimeoutError("Drive timeout")))
        self.assertEqual(cards["source_delivery"]["status"], "UNKNOWN")
        self.assertIn("TimeoutError", result["sources"]["storage_error"])
        with db.connection() as conn:
            self.assertEqual(conn.execute("select count(*) from sla_observation where subject like 'raw:%'").fetchone()[0], 0)

    def test_read_only_evaluation_records_nothing(self):
        self.check(at("08:30"), FakeRaw(delivered(at("07:30"), skip=("visits",))), record=False)
        with db.connection() as conn:
            self.assertEqual(conn.execute("select count(*) from sla_observation").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
