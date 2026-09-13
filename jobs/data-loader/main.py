"""Cloud Run raw-to-core flow.

1. Resolve the T-1 source folder in Cloud Storage.
2. Read every configured CSV entity from the Raw zone.
3. Skip object generations already accepted for this pipeline stage.
4. Validate records and add processing metadata.
5. Write invalid records to Cloud Storage quarantine.
6. Write valid typed records as Parquet in the Core zone.
7. Reconcile counts and record each entity result in BigQuery control metadata.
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
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.cloud import bigquery, storage
import pyarrow as pa
import pyarrow.parquet as pq

from ingestion_control import IngestionControl, RunContext, RunCounts
from validator import load_schema, validate_headers, validate_rows


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
LOGGER = logging.getLogger("wph-data-loader")


def main() -> None:
    project_id = os.getenv("GCP_PROJECT_ID")
    bucket_name = _required_env("GCS_BUCKET")
    source_prefix = os.getenv("SOURCE_PREFIX", "raw/wellness_pet")
    core_prefix = os.getenv("CORE_PREFIX", "core/wellness_pet")
    entities = _resolve_entities(
        configured_entities=os.getenv("ENTITIES"),
        legacy_entity=os.getenv("ENTITY"),
    )
    business_timezone = os.getenv("BUSINESS_TIMEZONE", "Asia/Bangkok")
    load_date = _resolve_load_date(
        override=os.getenv("LOAD_DATE"),
        timezone_name=business_timezone,
    )
    control_table = os.getenv(
        "BQ_CONTROL_TABLE",
        "control_wph.pipeline_run_logs",
    )
    pipeline_stage = os.getenv("PIPELINE_STAGE", "raw_to_core_v1")
    job_name = os.getenv("JOB_NAME", "wph-raw-to-core-v1")

    storage_client = storage.Client(project=project_id)
    bigquery_client = bigquery.Client(project=project_id)
    project_id = bigquery_client.project
    control = IngestionControl(
        client=bigquery_client,
        table_id=f"{project_id}.{control_table}",
    )
    bucket = storage_client.bucket(bucket_name)

    LOGGER.info(
        "Resolved raw-to-core batch: timezone=%s load_date=%s entities=%s",
        business_timezone,
        load_date,
        ",".join(entities),
    )

    failures: list[str] = []
    for entity in entities:
        try:
            _process_entity(
                bucket=bucket,
                control=control,
                job_name=job_name,
                pipeline_stage=pipeline_stage,
                entity=entity,
                source_prefix=source_prefix,
                core_prefix=core_prefix,
                load_date=load_date,
            )
        except Exception:
            failures.append(entity)

    if failures:
        raise RuntimeError(
            "Raw-to-core failed for entities: " + ", ".join(failures)
        )


def _process_entity(
    bucket: storage.Bucket,
    control: IngestionControl,
    job_name: str,
    pipeline_stage: str,
    entity: str,
    source_prefix: str,
    core_prefix: str,
    load_date: date,
) -> None:
    source_object = _build_source_object(
        source_prefix=source_prefix,
        load_date=load_date,
        entity=entity,
    )
    source_uri = f"gs://{bucket.name}/{source_object}"
    source_blob = bucket.blob(source_object)
    source_blob.reload()
    if source_blob.generation is None:
        raise RuntimeError(f"Missing GCS generation for {source_uri}")

    source_file = f"{source_uri}#{source_blob.generation}"
    batch_id = _build_batch_id(pipeline_stage, entity, source_file)
    core_object = _build_core_object(
        core_prefix=core_prefix,
        load_date=load_date,
        entity=entity,
    )

    already_processed = control.was_processed(batch_id)
    core_exists = bucket.blob(core_object).exists() if already_processed else False
    if _should_skip_source(already_processed, core_exists):
        LOGGER.info("Skipping previously processed file generation: %s", source_file)
        return
    if already_processed:
        LOGGER.warning(
            "Core output is missing; repairing from accepted source generation: gs://%s/%s",
            bucket.name,
            core_object,
        )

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

        processed_at = _utc_now()
        enriched_rows = [
            {
                **row,
                "_batch_id": context.batch_id,
                "_source_file": context.source_file,
                "_source_generation": str(source_blob.generation),
                "_processed_at": processed_at,
                "_schema_version": schema.get("schema_version", "v1"),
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
        loaded_count = _write_core_parquet(
            bucket=bucket,
            core_object=core_object,
            rows=enriched_rows,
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
        status = control.complete_run(
            context,
            counts,
            quarantine_uri=quarantine_uri,
        )
        LOGGER.info(
            "Completed %s: status=%s source=%d core=%d quarantine=%d output=gs://%s/%s",
            context.source_file,
            status,
            counts.source_record_count,
            counts.loaded_record_count,
            counts.quarantine_record_count,
            bucket.name,
            core_object,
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


def _write_core_parquet(
    bucket: storage.Bucket,
    core_object: str,
    rows: list[dict[str, Any]],
) -> int:
    if not rows:
        return 0

    table = pa.Table.from_pylist(rows)
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="snappy")
    bucket.blob(core_object).upload_from_string(
        sink.getvalue().to_pybytes(),
        content_type="application/vnd.apache.parquet",
    )
    return table.num_rows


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


def _build_core_object(
    core_prefix: str,
    load_date: date,
    entity: str,
) -> str:
    """Build the canonical Core-zone Parquet path."""
    normalized_prefix = core_prefix.strip("/")
    if not normalized_prefix:
        raise RuntimeError("CORE_PREFIX must not be empty")
    return f"{normalized_prefix}/load_date={load_date.isoformat()}/{entity}.parquet"


def _resolve_entities(
    configured_entities: str | None,
    legacy_entity: str | None,
) -> list[str]:
    """Resolve all configured schemas, or preserve the legacy one-entity override."""
    if configured_entities:
        requested = [item.strip() for item in configured_entities.split(",")]
        if requested == ["all"]:
            requested = []
    elif legacy_entity:
        requested = [legacy_entity.strip()]
    else:
        requested = []

    available = sorted(path.stem for path in (Path(__file__).parent / "schemas").glob("*.json"))
    entities = requested or available
    invalid = [entity for entity in entities if entity not in available]
    if invalid:
        raise RuntimeError("Missing schema for entities: " + ", ".join(invalid))
    if not entities:
        raise RuntimeError("No entity schemas were found")
    return entities


def _build_batch_id(pipeline_stage: str, entity: str, source_file: str) -> str:
    """Return a stable ID for one pipeline stage and GCS object generation."""
    identity = f"{pipeline_stage}|{entity}|{source_file}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    safe_entity = re.sub(r"[^A-Za-z0-9_]", "_", entity)
    return f"batch_{safe_entity}_{digest[:24]}"


def _should_skip_source(already_processed: bool, core_exists: bool) -> bool:
    """Skip only when both accepted control state and Core output still exist."""
    return already_processed and core_exists


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


if __name__ == "__main__":
    main()
