"""RAW → STG: validate the whole file before writing; no partial load or quarantine."""

import csv
import hashlib
import io
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from time import perf_counter

from ..schema import entity_schema, validate_header, validate_rows


IO_ATTEMPTS = 3
IO_BACKOFF_SECONDS = 0.5
TRANSIENT_HTTP_STATUS = {408, 429, 500, 502, 503, 504}
# Missing/forbidden files need a correction, not a retry.
_PERMANENT_OS_ERRORS = (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError, FileExistsError)
_sleep = time.sleep


def is_transient_io_error(exc: BaseException) -> bool:
    """Only network/storage hiccups are retried; schema and data errors never are."""
    if isinstance(exc, _PERMANENT_OS_ERRORS):
        return False
    if isinstance(exc, OSError):  # includes TimeoutError, ConnectionError, ssl/socket errors
        return True
    try:
        from googleapiclient.errors import HttpError
        from httplib2 import HttpLib2Error
    except ImportError:  # pragma: no cover - Drive extras not installed
        return False
    if isinstance(exc, HttpError):
        return int(getattr(exc.resp, "status", 0) or 0) in TRANSIENT_HTTP_STATUS
    return isinstance(exc, HttpLib2Error)


def with_io_retry(operation, counts: dict | None = None):
    """Run one storage call, retrying transient I/O failures with backoff."""
    for attempt in range(1, IO_ATTEMPTS + 1):
        try:
            result = operation()
        except Exception as exc:
            if attempt == IO_ATTEMPTS or not is_transient_io_error(exc):
                if counts is not None and attempt > 1:
                    counts["io_attempts"] = attempt
                raise
            _sleep(IO_BACKOFF_SECONDS * 2 ** (attempt - 1))
            continue
        if counts is not None and attempt > 1:
            counts["io_attempts"] = attempt
        return result


def preflight(entities: list[str], load_date: str, raw_store, step=None) -> tuple[dict, dict]:
    """Validate the complete batch structure before writing any STG output."""
    metadata, issues = {}, {}
    for entity in entities:
        relative_path = f"load_date={load_date}/{entity}.csv"
        started, started_at = perf_counter(), datetime.now(timezone.utc).isoformat()
        try:
            with step(entity, "READ_SOURCE") if step else nullcontext({}) as counts:
                text = with_io_retry(lambda: raw_store.read_text(relative_path), counts)
                checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
            with step(entity, "CHECK_SCHEMA") if step else nullcontext({}) as counts:
                reader = csv.DictReader(io.StringIO(text, newline=""))
                headers = reader.fieldnames or []
                validate_header(entity, headers)
                row_count = sum(1 for _ in reader)
                counts["source_rows"] = row_count
                if row_count == 0:
                    raise ValueError(f"Header-only or empty source: {raw_store.uri(relative_path)}")
            metadata[entity] = {
                "checksum": checksum,
                "source_rows": row_count,
                "source_path": raw_store.uri(relative_path),
                # Reuse the exact bytes validated during preflight. This avoids a
                # second Drive download and guarantees validation/load consistency.
                "text": text,
                "preflight_duration_ms": int((perf_counter() - started) * 1000),
                "preflight_started_at": started_at,
            }
        except Exception as exc:
            issues[entity] = str(exc)
    return metadata, issues


def run(
    entity: str,
    load_date: str,
    batch_id: str,
    raw_store,
    stg_store,
    source_text: str | None = None,
    source_path: str | None = None,
    step=None,
) -> dict:
    prepared = prepare(entity, load_date, batch_id, raw_store, source_text, source_path, step)
    if prepared["status"] == "FAILED":
        return prepared
    return write(prepared, stg_store, step)


def prepare(
    entity: str,
    load_date: str,
    batch_id: str,
    raw_store,
    source_text: str | None = None,
    source_path: str | None = None,
    step=None,
) -> dict:
    """Validate one file and build its STG content in memory; never writes."""
    relative_path = f"load_date={load_date}/{entity}.csv"
    text = (
        source_text
        if source_text is not None
        else with_io_retry(lambda: raw_store.read_text(relative_path))
    )
    resolved_source_path = source_path or raw_store.uri(relative_path)
    checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
    reader = csv.DictReader(io.StringIO(text, newline=""))
    headers = reader.fieldnames or []
    validate_header(entity, headers)
    rows = list(reader)
    if not rows:
        raise ValueError(f"Header-only or empty source: {raw_store.uri(relative_path)}")
    with step("VALIDATE_CLEAN") if step else nullcontext({}) as counts:
        valid, invalid = validate_rows(entity, rows)
        counts.update(source_rows=len(rows), valid_rows=len(valid), invalid_rows=len(invalid))
        if invalid:
            # Keep whole-file rejection behavior; the event must show failure too.
            counts["outcome"] = "FILE_REJECTED"
    if invalid:
        # Reject the entire file before any STG operation. Log locations/codes,
        # not source cell values (which can contain personal information).
        details = []
        primary_key = ", ".join(entity_schema(entity).get("primary_key", []))
        for row in invalid[:50]:
            for error in row["_error_codes"].split("|"):
                column, _, reason = error.partition(":")
                if column == "PRIMARY_KEY":
                    column = primary_key or column
                details.append(f"Row {row['_row_number']} | column {column} | {reason}")
        if len(invalid) > 50:
            details.append(f"Showing first 50 invalid rows; {len(invalid) - 50} more not shown.")
        return {
            "source_rows": len(rows),
            "loaded_rows": 0,
            # File-level rejection: all its rows are held back, including rows
            # that individually passed. The message states the invalid count.
            "rejected_rows": len(rows),
            "checksum": checksum,
            "source_path": resolved_source_path,
            "target_path": None,
            "quarantine_path": None,
            "status": "FAILED",
            "message": (
                f"Validation failed for {entity}.csv: {len(invalid)} invalid row(s) "
                f"out of {len(rows)}. No rows loaded; STG unchanged.\n" + "\n".join(details)
            ),
        }
    schema_version = entity_schema(entity).get("schema_version", "v1")
    ingested_at = datetime.now(timezone.utc).isoformat()
    output = io.StringIO(newline="")
    metadata_fields = [
        "_batch_id",
        "_load_date",
        "_source_file",
        "_ingested_at",
        "_schema_version",
        "_row_hash",
    ]
    writer = csv.DictWriter(output, fieldnames=headers + metadata_fields)
    writer.writeheader()
    for row in valid:
        row_hash = hashlib.sha256(
            "|".join(str(row.get(name, "")) for name in headers).encode("utf-8")
        ).hexdigest()
        writer.writerow(
            {
                **row,
                "_batch_id": batch_id,
                "_load_date": load_date,
                "_source_file": f"{entity}.csv",
                "_ingested_at": ingested_at,
                "_schema_version": schema_version,
                "_row_hash": row_hash,
            }
        )
    return {
        "relative_path": relative_path,
        "output": output.getvalue(),
        "source_rows": len(rows),
        "valid_rows": len(valid),
        "checksum": checksum,
        "source_path": resolved_source_path,
        "status": "READY",
    }


def stg_checksum(text):
    # Local text reads normalize newlines; Drive reads may preserve them.
    return hashlib.sha256(text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()


def write(prepared: dict, stg_store, step=None) -> dict:
    """Write one prepared (already validated) file to STG and reconcile it."""
    source_rows, valid_rows = prepared["source_rows"], prepared["valid_rows"]
    with step("WRITE_STG") if step else nullcontext({}) as counts:
        target = with_io_retry(
            lambda: stg_store.write_text(prepared["relative_path"], prepared["output"]), counts
        )
        counts["loaded_rows"] = valid_rows
    with step("VERIFY_STG") if step else nullcontext({}) as counts:
        actual = with_io_retry(lambda: stg_store.read_text(prepared["relative_path"]), counts)
        expected = stg_checksum(prepared["output"])
        if stg_checksum(actual) != expected:
            raise ValueError("STG readback differs from validated output")
        counts["stg_checksum"] = expected
    with step("RECONCILE") if step else nullcontext({}) as counts:
        counts.update(source_rows=source_rows, loaded_rows=valid_rows, rejected_rows=0)
        if source_rows != valid_rows:
            raise ValueError("Source and STG row counts do not match")
    return {
        "source_rows": source_rows,
        "loaded_rows": valid_rows,
        "rejected_rows": 0,
        "checksum": prepared["checksum"],
        "source_path": prepared["source_path"],
        "target_path": target,
        "quarantine_path": None,
        "status": "SUCCESS",
        "message": "All rows validated and loaded; source count matches STG count",
    }

