"""Cloud Run ingestion flow.

1. Read one CSV source file from Cloud Storage.
2. Skip files already accepted by ingestion control.
3. Validate records and add ingestion metadata.
4. Write invalid records to Cloud Storage quarantine.
5. Load valid records into the matching BigQuery Raw table.
6. Reconcile counts and record the execution result.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.api_core.exceptions import Conflict
from google.cloud import bigquery, storage

from ingestion_control import IngestionControl, RunContext, RunCounts
from validator import load_schema, validate_headers, validate_rows


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
LOGGER = logging.getLogger("wph-data-loader")


def main() -> None:
    project_id = os.getenv("GCP_PROJECT_ID")
    bucket_name = _required_env("GCS_BUCKET")
    source_prefix = os.getenv("SOURCE_PREFIX", "raw/wellness_pet")
    entity = os.getenv("ENTITY", "customers")
    business_timezone = os.getenv("BUSINESS_TIMEZONE", "Asia/Bangkok")
    load_date = _resolve_load_date(
        override=os.getenv("LOAD_DATE"),
        timezone_name=business_timezone,
    )
    source_object = _build_source_object(
        source_prefix=source_prefix,
        load_date=load_date,
        entity=entity,
    )
    raw_dataset = os.getenv("BQ_RAW_DATASET", "raw_wph")
    bq_location = os.getenv("BQ_LOCATION", "asia-southeast3")
    control_table = os.getenv(
        "BQ_CONTROL_TABLE",
        "control_wph.pipeline_run_logs",
    )
    job_name = os.getenv("JOB_NAME", "wph-data-loader")

    storage_client = storage.Client(project=project_id)
    bigquery_client = bigquery.Client(project=project_id)
    project_id = bigquery_client.project
    source_uri = f"gs://{bucket_name}/{source_object}"
    target_table = f"{project_id}.{raw_dataset}.{entity}"
    control = IngestionControl(
        client=bigquery_client,
        table_id=f"{project_id}.{control_table}",
    )

    bucket = storage_client.bucket(bucket_name)
    LOGGER.info(
        "Resolved T-1 source: timezone=%s load_date=%s object=%s",
        business_timezone,
        load_date,
        source_object,
    )
    source_blob = bucket.blob(source_object)
    source_blob.reload()
    if source_blob.generation is None:
        raise RuntimeError(f"Missing GCS generation for {source_uri}")

    source_file = f"{source_uri}#{source_blob.generation}"
    batch_id, load_job_id = _build_idempotency_ids(entity, source_file)

    if control.was_processed(entity, source_file):
        LOGGER.info("Skipping previously processed file generation: %s", source_file)
        return

    context = control.start_run(
        job_name,
        entity,
        source_file,
        batch_id=batch_id,
    )
    counts: RunCounts | None = None
    quarantine_uri: str | None = None

    try:
        rows, headers = _read_csv(source_blob)
        schema = load_schema(entity)
        validate_headers(headers, schema)
        valid_rows, invalid_rows = validate_rows(rows, schema)

        duplicate_count = sum(
            any(error["code"] == "DUPLICATE_KEY" for error in item["errors"])
            for item in invalid_rows
        )

        if invalid_rows:
            quarantine_uri = _write_quarantine(
                bucket=bucket,
                source_object=source_object,
                entity=entity,
                context=context,
                invalid_rows=invalid_rows,
            )

        ingested_at = _utc_now().isoformat()
        enriched_rows = [
            {
                **_to_json_record(row),
                "_batch_id": context.batch_id,
                "_source_file": context.source_file,
                "_ingested_at": ingested_at,
            }
            for row in valid_rows
        ]

        counts = RunCounts(
            source_record_count=len(rows),
            valid_record_count=len(valid_rows),
            invalid_record_count=len(invalid_rows),
            duplicate_record_count=duplicate_count,
            attempted_load_count=len(valid_rows),
            loaded_record_count=0,
            quarantine_record_count=len(invalid_rows),
        )
        loaded_count = _load_bigquery(
            client=bigquery_client,
            target_table=target_table,
            rows=enriched_rows,
            job_id=load_job_id,
            location=bq_location,
        )

        counts = RunCounts(
            source_record_count=counts.source_record_count,
            valid_record_count=counts.valid_record_count,
            invalid_record_count=counts.invalid_record_count,
            duplicate_record_count=counts.duplicate_record_count,
            attempted_load_count=counts.attempted_load_count,
            loaded_record_count=loaded_count,
            quarantine_record_count=counts.quarantine_record_count,
        )
        status = control.complete_run(context, counts)
        LOGGER.info(
            "Completed %s: status=%s source=%d loaded=%d quarantine=%d",
            context.source_file,
            status,
            counts.source_record_count,
            counts.loaded_record_count,
            counts.quarantine_record_count,
        )
        if status == "FAILED":
            raise RuntimeError("Record reconciliation failed")

    except Exception as error:
        control.fail_run(
            context,
            error_code=type(error).__name__,
            error_message=str(error),
            counts=counts,
            quarantine_uri=quarantine_uri,
        )
        LOGGER.exception("Ingestion failed for %s", context.source_file)
        raise


def _read_csv(blob: storage.Blob) -> tuple[list[dict[str, str]], list[str]]:
    text = blob.download_as_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    return rows, list(reader.fieldnames or [])


def _load_bigquery(
    client: bigquery.Client,
    target_table: str,
    rows: list[dict[str, Any]],
    job_id: str,
    location: str,
) -> int:
    if not rows:
        return 0

    try:
        job = client.load_table_from_json(
            rows,
            target_table,
            job_id=job_id,
            location=location,
            job_config=bigquery.LoadJobConfig(
                write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            ),
        )
    except Conflict:
        # A previous execution already submitted this exact source generation.
        # Reuse its result instead of creating a second append load job.
        job = client.get_job(job_id, location=location)
    job.result()
    return int(job.output_rows or 0)


def _write_quarantine(
    bucket: storage.Bucket,
    source_object: str,
    entity: str,
    context: RunContext,
    invalid_rows: list[dict[str, Any]],
) -> str:
    load_date_match = re.search(r"load_date=([^/]+)", source_object)
    load_date = load_date_match.group(1) if load_date_match else _utc_now().date().isoformat()
    object_name = (
        f"quarantine/wellness_pet/load_date={load_date}/"
        f"{entity}/{context.batch_id}.jsonl"
    )
    payload = "\n".join(
        json.dumps(
            {
                **item,
                "batch_id": context.batch_id,
                "source_file": context.source_file,
                "quarantined_at": _utc_now().isoformat(),
            },
            ensure_ascii=False,
        )
        for item in invalid_rows
    )
    bucket.blob(object_name).upload_from_string(
        payload,
        content_type="application/x-ndjson",
    )
    return f"gs://{bucket.name}/{object_name}"


def _to_json_record(row: dict[str, Any]) -> dict[str, Any]:
    converted = {}
    for key, value in row.items():
        if isinstance(value, (date, datetime)):
            converted[key] = value.isoformat()
        elif isinstance(value, Decimal):
            converted[key] = str(value)
        else:
            converted[key] = value
    return converted


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _resolve_load_date(
    override: str | None,
    timezone_name: str,
    now: datetime | None = None,
) -> date:
    """Return an explicit backfill date or yesterday in the business timezone."""
    if override:
        try:
            return date.fromisoformat(override)
        except ValueError as error:
            raise RuntimeError("LOAD_DATE must use YYYY-MM-DD") from error

    try:
        business_tz = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise RuntimeError(
            f"Unknown BUSINESS_TIMEZONE: {timezone_name}"
        ) from error

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise RuntimeError("now must be timezone-aware")
    return current_time.astimezone(business_tz).date() - timedelta(days=1)


def _build_source_object(
    source_prefix: str,
    load_date: date,
    entity: str,
) -> str:
    """Build the daily source path for one entity."""
    normalized_prefix = source_prefix.strip("/")
    normalized_entity = entity.strip()
    if not normalized_prefix:
        raise RuntimeError("SOURCE_PREFIX must not be empty")
    if not re.fullmatch(r"[A-Za-z0-9_]+", normalized_entity):
        raise RuntimeError("ENTITY may contain only letters, numbers, and underscores")
    return (
        f"{normalized_prefix}/load_date={load_date.isoformat()}/"
        f"{normalized_entity}.csv"
    )


def _build_idempotency_ids(entity: str, source_file: str) -> tuple[str, str]:
    """Return stable IDs for one immutable GCS object generation."""
    digest = hashlib.sha256(source_file.encode("utf-8")).hexdigest()
    safe_entity = re.sub(r"[^A-Za-z0-9_]", "_", entity)
    return (
        f"batch_{digest[:24]}",
        f"wph_load_{safe_entity}_{digest[:32]}",
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


if __name__ == "__main__":
    main()
