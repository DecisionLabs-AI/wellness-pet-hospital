"""Faster STG gate (one listing per zone, 3 download workers) and PostgreSQL reuse of the verified STG bytes.

Full checksum verification is unchanged: every candidate STG and RAW file is downloaded and hashed on every check.
Partial, missing or modified batches stay blocked at queue time AND at execution time.
"""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.pipeline import runner
from app.pipeline.postgres_dwh import PostgresCurrentDwh
from app.pipeline.registry import RAW_ENTITIES
from app.pipeline.tasks import raw_to_stg
from app.storage import LocalZoneStorage
from support import csv_text, valid_row

DAY = "2026-11-08"
PG = "wph_stg_to_postgres"


class CountingStore(LocalZoneStorage):
    def __init__(self, root):
        super().__init__(root)
        self.reads, self.active, self.peak, self.lock = [], 0, 0, threading.Lock()

    def read_text(self, relative_path):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.reads.append(relative_path)
        try:
            time.sleep(0.01)
            return super().read_text(relative_path)
        finally:
            with self.lock:
                self.active -= 1


def path(entity):
    return f"load_date={DAY}/{entity}.csv"


class StgGatePerfTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-gate-perf-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.stores = {zone: CountingStore(root / zone) for zone in ("raw", "stg", "mart")}
        for context in (patch.object(db, "DB_PATH", root / "operations.db"),
                        patch.object(runner, "storage_backend", side_effect=self.stores.__getitem__)):
            context.start()
            self.addCleanup(context.stop)
        db.init_db()
        for entity in RAW_ENTITIES:
            record = valid_row(entity)
            if entity == "invoice_items":
                record["total_amount"] = "90.00"
            self.stores["raw"].write_text(path(entity), csv_text(entity, [record]))
        with patch.object(runner.EXECUTOR, "submit"):
            run = runner.start_run(runner.RAW_DAG_ID, DAY)
        runner._execute_run(run["run_id"], runner.RAW_DAG_ID, DAY, list(RAW_ENTITIES), None)
        self.assertEqual(db.row("select status from pipeline_run where run_id=?", (run["run_id"],))["status"], "SUCCESS")
        for store in self.stores.values():
            store.reads.clear()
            store.peak = 0

    def test_complete_batch_verifies_every_file_and_returns_the_verified_bytes(self):
        batch, verified = runner._verify_stg_batch(DAY)
        self.assertTrue(batch["complete"], batch["problems"])
        self.assertEqual(sorted(verified), sorted(RAW_ENTITIES))
        for entity, entry in verified.items():
            self.assertEqual(raw_to_stg.stg_checksum(entry["text"]), entry["checksum"])
            self.assertEqual(entry["text"], LocalZoneStorage.read_text(self.stores["stg"], path(entity)))
        # Full content check: each STG and RAW file read exactly once per check, at most 3 at a time.
        self.assertEqual(sorted(self.stores["stg"].reads), sorted(map(path, RAW_ENTITIES)))
        self.assertEqual(sorted(self.stores["raw"].reads), sorted(map(path, RAW_ENTITIES)))
        self.assertLessEqual(max(self.stores["stg"].peak, self.stores["raw"].peak), 3)
        # The public result never carries file contents (it is stored in run metadata / API responses).
        self.assertNotIn("text", repr(runner.verify_stg_batch(DAY)))

    def assert_blocked(self, expected):
        batch, verified = runner._verify_stg_batch(DAY)
        self.assertFalse(batch["complete"])
        self.assertIn(expected, " ".join(batch["problems"]))
        self.assertEqual(verified, {})  # nothing is reusable from an incomplete batch
        for dag in (PG, runner.OPS_ID):
            with self.assertRaisesRegex(ValueError, "STG batch"):
                runner.start_run(dag, DAY)

    def test_modified_stg_is_blocked(self):
        LocalZoneStorage.write_text(self.stores["stg"], path("pets"), "tampered")
        self.assert_blocked("pets: STG missing, changed or not verified")

    def test_missing_stg_is_blocked(self):
        self.stores["stg"].delete(path("visits"))
        self.assert_blocked("visits: STG missing, changed or not verified")

    def test_modified_raw_is_blocked(self):
        LocalZoneStorage.write_text(self.stores["raw"], path("species"), csv_text("species", []))
        self.assert_blocked("species: RAW missing or changed")

    def test_partial_batch_is_blocked(self):
        with db.connection() as conn:
            conn.execute("update task_run set status='FAILED' where task_id='breeds'")
        self.assert_blocked("breeds: FAILED")

    def test_change_after_queue_is_blocked_at_execution(self):
        with patch.object(runner.EXECUTOR, "submit"):
            queued = runner.start_run(PG, DAY)
        LocalZoneStorage.write_text(self.stores["stg"], path("customers"), "tampered after queue")
        with patch.object(PostgresCurrentDwh, "__init__", side_effect=AssertionError("must not prepare")):
            runner._execute_run(queued["run_id"], PG, DAY, queued["tasks"], None)
        run = db.row("select status,error_message from pipeline_run where run_id=?", (queued["run_id"],))
        self.assertEqual(run["status"], "FAILED")
        self.assertIn("customers: STG missing, changed or not verified", run["error_message"])

    def context(self, verified):
        context = PostgresCurrentDwh.__new__(PostgresCurrentDwh)
        context.stg, context.load_date, context.cache, context._available = self.stores["stg"], DAY, {}, None
        context.verified_sources = verified
        return context

    def test_postgres_prepares_from_verified_bytes_without_downloading_again(self):
        _, verified = runner._verify_stg_batch(DAY)
        self.stores["stg"].reads.clear()
        context = self.context(verified)
        source = context.sources([DAY], ["pets", "customers"])[DAY]
        self.assertEqual(self.stores["stg"].reads, [])
        self.assertEqual(len(source["pets"]), 1)
        self.assertEqual(context.source_uri(path("pets")), verified["pets"]["uri"])

    def test_reused_bytes_must_match_the_verified_checksum(self):
        _, verified = runner._verify_stg_batch(DAY)
        verified["pets"] = {**verified["pets"], "text": verified["pets"]["text"] + "extra\n"}
        with self.assertRaisesRegex(ValueError, "does not match the verified batch: pets.csv"):
            self.context(verified).sources([DAY], ["pets"])

    def test_without_verified_bytes_postgres_reads_storage_as_before(self):
        source = self.context({}).sources([DAY], ["pets"])[DAY]
        self.assertEqual(len(source["pets"]), 1)
        self.assertIn(path("pets"), self.stores["stg"].reads)


class CanonicalRowsTests(unittest.TestCase):
    def test_canonical_output_is_reused_as_fresh_copies_with_the_same_hash(self):
        from app.pipeline import postgres_dwh as pg
        sample = {"integer": " 7 ", "decimal": "90.50", "boolean": "true", "date": "2026-11-08",
                  "timestamp": "2026-11-08T01:02:03Z", "string": " Vaccine "}
        contract = pg.contracts()["dim_product"]["columns"]
        rows = [{name: sample.get(rule["type"], "x") for name, rule in contract.items()}]
        once = pg.canonical_rows("dim_product", rows)
        again = pg.canonical_rows("dim_product", once)
        self.assertEqual(again, pg._canonicalize("dim_product", once))   # idempotent: skipping changes nothing
        self.assertIsNot(again[0], once[0])                              # callers still get fresh dicts
        self.assertEqual(pg.content_hash("dim_product", once), pg.content_hash("dim_product", rows))
        plain = [dict(row) for row in once]                              # untagged input is fully re-validated
        plain[0][next(iter(contract))] = "not-a-number"
        with self.assertRaises(Exception):
            pg.canonical_rows("dim_product", plain)


if __name__ == "__main__":
    unittest.main()
