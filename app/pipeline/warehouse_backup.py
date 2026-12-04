"""Verified SQLite snapshot → fixed Drive DWH files (never sync a live DB).

Consumers use dwh/warehouse.db and dwh/metadata.json. Legacy run-specific
backups are not touched. A failed update attempts to restore the previous pair.
"""

import hashlib
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .registry import MART_TASKS
from .sqlite_dwh import SQLiteWarehouse, warehouse_path


def backup_warehouse(run_id, drive_store=None, source_path=None):
    from ..storage import _drive_dwh_storage
    from .tasks import stg_to_dwh as loader

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError("Invalid backup run ID")
    source = Path(source_path or warehouse_path()).resolve()
    if not source.is_file():
        raise FileNotFoundError("Local warehouse.db does not exist; nothing uploaded")
    with tempfile.TemporaryDirectory(prefix="wph-warehouse-backup-") as directory:
        snapshot = Path(directory) / "warehouse.db"
        # Backup API includes committed pages even when the live database uses WAL.
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(snapshot)) as dst:
                src.backup(dst)
        view = SQLiteWarehouse.__new__(SQLiteWarehouse)
        view.path = snapshot
        reports = {}
        with closing(view.connect(readonly=True)) as conn:
            if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
                raise ValueError("SQLite snapshot integrity check failed; nothing uploaded")
            for table in MART_TASKS:
                report = view.report(table)
                if not report or report.get("reconciliation_status") != "PASSED":
                    return {"status": "SKIPPED_INCOMPLETE", "reason": f"{table} has no verified report; previous backup retained"}
                rows = view._read(conn, table)
                loader._validate_output(table, rows)
                if len(rows) != report["actual_rows"] or loader._content_hash(table, rows) != report["verified_content_sha256"]:
                    raise ValueError(f"Snapshot does not match verified report: {table}; nothing uploaded")
                view._verify(conn, table, {"rows": rows, "expected_totals": report["expected_totals"]})
                reports[table] = report
        first = next(iter(reports.values()))
        if any(r["source_dates"] != first["source_dates"] or r["as_of_date"] != first["as_of_date"] for r in reports.values()):
            return {"status": "SKIPPED_INCOMPLETE", "reason": "Nine tables have different cutoffs; previous complete backup retained"}
        data = snapshot.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        drive = drive_store or _drive_dwh_storage()
        path, metadata_path = "warehouse.db", "metadata.json"
        previous_db = drive.read_bytes(path) if drive.exists(path) else None
        previous_metadata = drive.read_text(metadata_path) if drive.exists(metadata_path) else None
        try:
            url = drive.write_bytes(path, data, "application/vnd.sqlite3")
            downloaded = drive.read_bytes(path)
            if hashlib.sha256(downloaded).hexdigest() != digest:
                raise ValueError("Drive DWH checksum mismatch")
            manifest = {"status": "VERIFIED", "run_id": run_id, "as_of_date": first["as_of_date"],
                        "source_dates": first["source_dates"], "file_url": url, "relative_path": path,
                        "sha256": digest, "size_bytes": len(data), "verified_at": loader._now(),
                        "table_counts": {t: r["actual_rows"] for t, r in reports.items()}}
            drive.write_text(metadata_path, json.dumps(manifest, indent=2), "application/json")
            if json.loads(drive.read_text(metadata_path)) != manifest:
                raise ValueError("Drive DWH metadata readback mismatch")
        except Exception as error:
            # Drive cannot atomically update two files. Keep consumers honest:
            # they must compare metadata.sha256 before opening the downloaded DB.
            try:
                if previous_db is not None:
                    drive.write_bytes(path, previous_db, "application/vnd.sqlite3")
                    if hashlib.sha256(drive.read_bytes(path)).digest() != hashlib.sha256(previous_db).digest():
                        raise ValueError("Previous warehouse.db could not be verified")
                if previous_metadata is not None:
                    drive.write_text(metadata_path, previous_metadata, "application/json")
                    if drive.read_text(metadata_path) != previous_metadata:
                        raise ValueError("Previous metadata.json could not be verified")
            except Exception as restore_error:
                raise RuntimeError(f"DWH publication failed and restore failed; do not consume Drive DWH until repaired: {restore_error}") from error
            raise
        return manifest
