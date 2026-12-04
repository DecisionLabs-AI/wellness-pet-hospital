"""Bounded, read-only SQL access to public warehouse tables only.

Never connects to operations.db, creates a database, or initializes DWH tables.
SQLite authorization is the security boundary, not SQL keyword matching.
"""

import json
import math
import csv
import io
import sqlite3
import time
from contextlib import contextmanager
from datetime import date

from .pipeline.registry import MART_TASKS, RAW_ENTITIES
from .pipeline.sqlite_dwh import warehouse_path
from .storage import storage_backend, LocalZoneStorage, GoogleDriveZoneStorage

MAX_ROWS = 500
TIMEOUT_SECONDS = 3
MAX_SQL_LENGTH = 20_000
MAX_RESULT_BYTES = 500_000
MAX_CELL_LENGTH = 2_000
SAFE_FUNCTIONS = frozenset("""
    abs avg cast ceil ceiling char coalesce concat concat_ws count date datetime
    dense_rank first_value floor format glob hex if ifnull iif instr julianday
    lag last_value lead length like likelihood likely lower ltrim max min mod
    nth_value ntile nullif percent_rank printf quote rank replace round row_number
    rtrim sign strftime substr substring sum time timediff total trim typeof
    unicode unixepoch unlikely upper sqlite_version
""".split())


class ExplorerError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


@contextmanager
def _connection():
    path = warehouse_path().resolve()
    if not path.is_file():
        raise ExplorerError("Warehouse not found. Run STG → DWH first.", 404)
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100_000)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_LENGTH)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 100)
        conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 50)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 20)
        deadline = time.monotonic() + TIMEOUT_SECONDS
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        yield conn
    finally:
        conn.close()


def _error(exc):
    text = str(exc)
    if "interrupt" in text.lower():
        return ExplorerError(f"Query stopped after {TIMEOUT_SECONDS} seconds. Add filters or simplify the query.", 408)
    if "locked" in text.lower():
        return ExplorerError("Warehouse is busy loading. Please retry in a moment.", 409)
    return ExplorerError(f"SQL error: {text}")


def catalog():
    """Internal fixed-name metadata queries; no caller-supplied identifiers."""
    try:
        with _connection() as conn:
            tables = []
            for name in MART_TASKS:
                found = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
                if not found:
                    continue
                columns = [{"name": r[1], "type": r[2], "nullable": not bool(r[3] or r[5]), "primary_key": bool(r[5])}
                           for r in conn.execute(f'PRAGMA table_info("{name}")')]
                count = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                tables.append({"name": name, "kind": "Dimension" if name.startswith("dim_") else "Fact",
                               "row_count": count, "columns": columns})
            return {"database": "warehouse.db", "read_only": True, "tables": tables,
                    "max_rows": MAX_ROWS, "timeout_seconds": TIMEOUT_SECONDS}
    except sqlite3.Error as exc:
        raise _error(exc) from exc


def _authorize(action, arg1, arg2, database, source):
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE}:
        return sqlite3.SQLITE_OK
    # COUNT(*) may report an empty column and no database name. Connections
    # contain only main; ATTACH/temp creation are denied below.
    if action == sqlite3.SQLITE_READ and arg1 in MART_TASKS and (
        database == "main" or (database is None and arg2 == "")
    ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and str(arg2).lower() in SAFE_FUNCTIONS:
        return sqlite3.SQLITE_OK
    # Blocks DDL/DML, PRAGMA, ATTACH, transactions, extension/file functions,
    # internal metadata and reads from anything other than the nine public tables.
    return sqlite3.SQLITE_DENY


# Source browsing uses the already configured RAW/STG adapter. It never writes,
# imports CSV into SQLite, or infers source column types from a data sample.
MAX_CSV_BYTES = 10 * 1024 * 1024


def _source_store(zone, load_date=None):
    if zone not in {"raw", "stg"}:
        raise ExplorerError("Choose RAW or STG for CSV preview.")
    if load_date is not None:
        try:
            if date.fromisoformat(load_date).isoformat() != load_date:
                raise ValueError
        except ValueError:
            raise ExplorerError("Load date must be a valid YYYY-MM-DD date.")
    try:
        return storage_backend(zone)
    except Exception as exc:
        raise ExplorerError(f"Cannot connect to {zone.upper()}. Check the configured storage and Google sign-in.", 503) from exc


def _source_backend(store):
    return "google_drive" if isinstance(store, GoogleDriveZoneStorage) else "local"


def source_dates(zone):
    store = _source_store(zone)
    try:
        return {"zone": zone, "backend": _source_backend(store), "load_dates": store.list_partitions()}
    except Exception as exc:
        raise ExplorerError(f"Cannot list {zone.upper()} dates. Check Drive access, connection and duplicate partition names.", 503) from exc


def _source_inventory(store, load_date):
    """Resolve exactly one existing partition and its expected CSV files."""
    if isinstance(store, GoogleDriveZoneStorage):
        store.list_partitions()
        folder = store._partition_folders.get(load_date)
        if not folder:
            raise ExplorerError(f"No source partition for {load_date}.", 404)
        result = {}
        for item in store._children(store.service, folder):
            name = item["name"]
            if name not in {entity + ".csv" for entity in RAW_ENTITIES}:
                continue
            if name in result:
                raise ExplorerError(f"Duplicate source file: {name}. Resolve the duplicate before previewing.", 409)
            if not item["mimeType"].startswith("application/vnd.google-apps"):
                result[name] = item
        return result
    root = store.root.resolve()
    partition = (root / f"load_date={load_date}").resolve()
    if not partition.is_relative_to(root) or not partition.is_dir():
        raise ExplorerError(f"No source partition for {load_date}.", 404)
    return {entity + ".csv": path for entity in RAW_ENTITIES
            if (path := (partition / (entity + ".csv")).resolve()).is_relative_to(root) and path.is_file()}


def source_catalog(zone, load_date):
    store = _source_store(zone, load_date)
    try:
        files = _source_inventory(store, load_date)
        return {"zone": zone, "backend": _source_backend(store), "load_date": load_date,
                "tables": [{"name": entity, "kind": "Entity", "available": entity + ".csv" in files,
                            "row_count": None, "columns": []} for entity in RAW_ENTITIES]}
    except ExplorerError:
        raise
    except Exception as exc:
        raise ExplorerError(f"Cannot read the {zone.upper()} file list for {load_date}. Check Drive access and connection.", 503) from exc


def source_preview(zone, load_date, entity):
    if entity not in RAW_ENTITIES:
        raise ExplorerError("Choose one of the listed source entities.")
    store = _source_store(zone, load_date)
    started = time.perf_counter()
    try:
        item = _source_inventory(store, load_date).get(entity + ".csv")
        if item is None:
            raise ExplorerError(f"Missing {entity}.csv in {zone.upper()} for {load_date}.", 404)
        if isinstance(store, GoogleDriveZoneStorage):
            # Resolve metadata before downloading stored, non-native CSV bytes.
            metadata = store.service.files().get(fileId=item["id"], fields="id,name,mimeType,size", supportsAllDrives=True).execute()
            if metadata["mimeType"].startswith("application/vnd.google-apps"):
                raise ExplorerError("Preview supports stored CSV files, not native Google documents.")
            if int(metadata.get("size", MAX_CSV_BYTES + 1)) > MAX_CSV_BYTES:
                raise ExplorerError("CSV preview supports files up to 10 MB.", 413)
            request = store.service.files().get_media(fileId=metadata["id"], supportsAllDrives=True)
            request.headers["Range"] = f"bytes=0-{MAX_CSV_BYTES}"
            content = request.execute()
        else:
            if item.stat().st_size > MAX_CSV_BYTES:
                raise ExplorerError("CSV preview supports files up to 10 MB.", 413)
            with item.open("rb") as handle:
                content = handle.read(MAX_CSV_BYTES + 1)
        if len(content) > MAX_CSV_BYTES:
            raise ExplorerError("CSV preview supports files up to 10 MB.", 413)
        reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        headers = next(reader, [])
        if not headers:
            raise ExplorerError("Source file is empty — no CSV header found.", 422)
        if len(headers) > 150:
            raise ExplorerError("CSV preview supports up to 150 columns.", 413)
        count, records, size, shortened = 0, [], 0, False
        for record in reader:
            if not record:  # Ignore blank lines, like the pipeline CSV reader.
                continue
            if len(record) != len(headers):
                raise ExplorerError(f"CSV row ending at line {reader.line_num} has {len(record)} values; expected {len(headers)}.", 422)
            count += 1
            if count <= 100:
                shortened = shortened or any(len(cell) > MAX_CELL_LENGTH for cell in record)
                values = [cell[:MAX_CELL_LENGTH] + ("…" if len(cell) > MAX_CELL_LENGTH else "") for cell in record]
                size += len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
                if size <= MAX_RESULT_BYTES:
                    records.append(values)
        return {"zone": zone, "backend": _source_backend(store), "load_date": load_date, "entity": entity,
                "source_path": f"{zone}/load_date={load_date}/{entity}.csv", "columns": headers,
                "column_info": [{"name": name, "type": "CSV text", "nullable": None, "primary_key": False} for name in headers],
                "rows": records, "returned_rows": len(records), "total_rows": count,
                "truncated": count > len(records), "cells_truncated": shortened, "read_only": True,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}
    except ExplorerError:
        raise
    except (csv.Error, UnicodeDecodeError) as exc:
        raise ExplorerError("Cannot preview this CSV. Check UTF-8 encoding, quoted values and column lengths.", 422) from exc
    except Exception as exc:
        raise ExplorerError(f"Cannot read {entity}.csv from {zone.upper()}. Check Drive access and connection, then retry.", 503) from exc


def query(sql: str, max_rows: int = 100):
    if not sql.strip():
        raise ExplorerError("Enter a SELECT query first.")
    if len(sql) > MAX_SQL_LENGTH:
        raise ExplorerError(f"SQL is limited to {MAX_SQL_LENGTH:,} characters.")
    if not 1 <= max_rows <= MAX_ROWS:
        raise ExplorerError(f"Row limit must be between 1 and {MAX_ROWS}.")
    started = time.perf_counter()
    try:
        with _connection() as conn:
            conn.set_authorizer(_authorize)
            cursor = conn.execute(sql)  # execute, not executescript: one statement only
            if cursor.description is None:
                raise ExplorerError("Only read-only SELECT / WITH queries are allowed.")
            columns = [item[0] for item in cursor.description]
            records = cursor.fetchmany(max_rows + 1)
            truncated = len(records) > max_rows
            result, size, cells_truncated = [], 0, False
            for record in records[:max_rows]:
                values = []
                for value in record:
                    if isinstance(value, float) and not math.isfinite(value):
                        value = str(value)
                    if isinstance(value, bytes):
                        value = f"[BLOB: {len(value)} bytes]"
                    if isinstance(value, str) and len(value) > MAX_CELL_LENGTH:
                        value = value[:MAX_CELL_LENGTH] + "…"
                        cells_truncated = True
                    values.append(value)
                size += len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
                if size > MAX_RESULT_BYTES:
                    truncated = True
                    break
                result.append(values)
            return {"columns": columns, "rows": result, "returned_rows": len(result),
                    "truncated": truncated, "cells_truncated": cells_truncated,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "max_rows": max_rows, "read_only": True}
    except sqlite3.Error as exc:
        if "authoriz" in str(exc).lower() or "prohibited" in str(exc).lower():
            raise ExplorerError("Read-only access: use SELECT / WITH on the listed Dim and Fact tables only. Changes, PRAGMA, files and internal tables are blocked.") from exc
        raise _error(exc) from exc
