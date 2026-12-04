"""Backups are verified using temporary DBs and in-memory Drive, no network."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.pipeline.registry import MART_TASKS
from app.pipeline.sqlite_dwh import SQLiteWarehouse
from app.pipeline.tasks import stg_to_dwh as loader
from app.pipeline.warehouse_backup import backup_warehouse
from support import valid_row


class MemoryDrive:
    def __init__(self):
        self.files = {}
        self.corrupt = False

    def write_bytes(self, path, data, mime_type):
        self.files[path] = b"corrupt" if self.corrupt else data
        self.corrupt = False
        return "https://drive.google.com/file/d/test-db/view"

    def read_bytes(self, path):
        return self.files[path]

    def exists(self, path):
        return path in self.files

    def write_text(self, path, text, mime_type):
        self.files[path] = text

    def read_text(self, path):
        return self.files[path]


class WarehouseBackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wph-backup-tests-")
        self.addCleanup(temp.cleanup)
        self.db = SQLiteWarehouse(Path(temp.name) / "warehouse.db")
        self.drive = MemoryDrive()
        for table in MART_TASKS:
            source = {name: [valid_row(name)] for name in loader.SOURCES[table]}
            rows = loader._build(table, "2026-11-08", source)
            proposal = {"rows": rows, "source_dates": ["2026-11-08"], "as_of_date": "2026-11-08",
                        "input_rows": 1, "expected_totals": loader._totals(table, rows)}
            self.db.publish(table, proposal, "fixture")

    def backup(self, run="test-run"):
        return backup_warehouse(run, self.drive, self.db.path)

    def test_valid_snapshot_uploaded_and_reusable_db_downloaded(self):
        result = self.backup()
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(len(result["table_counts"]), 9)
        self.assertEqual(json.loads(self.drive.files["metadata.json"]), result)
        self.assertEqual(set(self.drive.files), {"warehouse.db", "metadata.json"})
        restored = self.db.path.parent / "restored.db"
        restored.write_bytes(self.drive.read_bytes(result["relative_path"]))
        with closing(sqlite3.connect(restored)) as conn:
            self.assertEqual(conn.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("select count(*) from fct_visits").fetchone()[0], 1)

    def test_wrong_uploaded_bytes_do_not_advance_previous_latest(self):
        first = self.backup("first-run")
        previous_db = self.drive.files["warehouse.db"]
        self.drive.corrupt = True
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.backup("second-run")
        self.assertEqual(json.loads(self.drive.files["metadata.json"]), first)
        self.assertEqual(self.drive.files["warehouse.db"], previous_db)
        self.assertIn(first["relative_path"], self.drive.files)

    def test_rerun_updates_fixed_files_and_preserves_legacy_backups(self):
        self.drive.files["sqlite_backups/old-run/warehouse.db"] = b"legacy"
        self.backup("first-run")
        second = self.backup("second-run")
        self.assertEqual(second["relative_path"], "warehouse.db")
        self.assertEqual(json.loads(self.drive.files["metadata.json"])["run_id"], "second-run")
        self.assertEqual(set(self.drive.files), {"warehouse.db", "metadata.json", "sqlite_backups/old-run/warehouse.db"})
        self.assertEqual(self.drive.files["sqlite_backups/old-run/warehouse.db"], b"legacy")

    def test_failed_metadata_update_restores_previous_file_pair(self):
        first = self.backup("first-run")
        before = dict(self.drive.files)
        original = self.drive.write_text
        called = []
        def write(path, text, mime_type):
            if not called:
                called.append(True)
                self.drive.files[path] = "{}"
            else:
                original(path, text, mime_type)
        self.drive.write_text = write
        with self.assertRaisesRegex(ValueError, "metadata readback mismatch"):
            self.backup("second-run")
        self.assertEqual(self.drive.files, before)
        self.assertEqual(json.loads(self.drive.files["metadata.json"]), first)

    def test_modified_local_rows_are_rejected_before_upload(self):
        with closing(self.db.connect()) as conn, conn:
            conn.execute("update dim_branch set branch_name='tampered'")
        with self.assertRaisesRegex(ValueError, "does not match verified report"):
            self.backup()
        self.assertEqual(self.drive.files, {})

    def test_mixed_cutoffs_and_missing_reports_do_not_publish(self):
        with closing(self.db.connect()) as conn, conn:
            report = self.db.report("dim_branch")
            report["as_of_date"] = "2026-11-09"
            conn.execute("update _warehouse_state set report_json=? where table_name='dim_branch'", (json.dumps(report),))
        self.assertEqual(self.backup()["status"], "SKIPPED_INCOMPLETE")
        with closing(self.db.connect()) as conn, conn:
            conn.execute("delete from _warehouse_state where table_name='fct_visits'")
        self.assertEqual(self.backup()["status"], "SKIPPED_INCOMPLETE")
        self.assertEqual(self.drive.files, {})

    def test_tampered_integer_cents_are_not_uploaded(self):
        with closing(self.db.connect()) as conn, conn:
            conn.execute("update fct_payments set paid_amount_cents=paid_amount_cents+1")
        with self.assertRaisesRegex(ValueError, "exact-money mismatch"):
            self.backup()
        self.assertEqual(self.drive.files, {})

    def test_sqlite_backup_handles_committed_wal_pages(self):
        with closing(self.db.connect()) as keeper:
            keeper.execute("pragma journal_mode=WAL")
            keeper.execute("pragma wal_autocheckpoint=0")
            keeper.execute("create table wal_snapshot_check (value text)")
            keeper.execute("insert into wal_snapshot_check values ('committed')")
            keeper.commit()
            result = self.backup()
            restored = self.db.path.parent / "wal-restore.db"
            restored.write_bytes(self.drive.read_bytes(result["relative_path"]))
            with closing(sqlite3.connect(restored)) as conn:
                self.assertEqual(conn.execute("select value from wal_snapshot_check").fetchone()[0], "committed")


if __name__ == "__main__":
    unittest.main()
