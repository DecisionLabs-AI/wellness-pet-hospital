"""Ingestion control flow.

1. Check whether the source file was already processed.
2. Create run, batch, and log identifiers.
3. Record the job as ``RUNNING``.
4. Reconcile source, loaded, and quarantined record counts.
5. Record ``SUCCESS``, ``PARTIAL_SUCCESS``, or ``FAILED``.
6. Track retries and issue resolution without overwriting execution history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from google.cloud import bigquery


@dataclass(frozen=True)
class RunContext:
    log_id: str
    run_id: str
    batch_id: str
    job_name: str
    source_entity: str
    source_file: str


@dataclass(frozen=True)
class RunCounts:
    source_record_count: int
    valid_record_count: int
    invalid_record_count: int
    duplicate_record_count: int
    attempted_load_count: int
    loaded_record_count: int
    quarantine_record_count: int


class IngestionControl:
    """Read and write ingestion state in BigQuery."""

    def __init__(
        self,
        client: bigquery.Client | None = None,
        table_id: str | None = None,
    ) -> None:
        self.client = client or bigquery.Client()
        self.table_id = (
            table_id
            or f"{self.client.project}.control_wph.pipeline_run_logs"
        )

    def was_processed(self, source_entity: str, source_file: str) -> bool:
        """Return True when the exact entity/file was already accepted."""
        query = f"""
            SELECT 1
            FROM `{self.table_id}`
            WHERE source_entity = @source_entity
              AND source_file = @source_file
              AND execution_status IN ('SUCCESS', 'PARTIAL_SUCCESS')
            LIMIT 1
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("source_entity", "STRING", source_entity),
                bigquery.ScalarQueryParameter("source_file", "STRING", source_file),
            ]
        )
        return next(iter(self.client.query(query, job_config=job_config).result()), None) is not None

    def start_run(
        self,
        job_name: str,
        source_entity: str,
        source_file: str,
        *,
        run_id: str | None = None,
        batch_id: str | None = None,
        retry_of_run_id: str | None = None,
    ) -> RunContext:
        """Insert a RUNNING log row and return its identifiers."""
        now = _utc_now()
        context = RunContext(
            log_id=f"log_{uuid4().hex}",
            run_id=run_id or f"run_{uuid4().hex}",
            batch_id=batch_id or f"batch_{now:%Y%m%d}_{uuid4().hex[:12]}",
            job_name=job_name,
            source_entity=source_entity,
            source_file=source_file,
        )
        row = {
            **context.__dict__,
            "source_file_count": 1,
            "execution_status": "RUNNING",
            "resolution_status": "NOT_REQUIRED",
            "retry_of_run_id": retry_of_run_id,
            "started_at": now,
            "created_at": now,
            "updated_at": now,
        }
        columns = ", ".join(row)
        placeholders = ", ".join(f"@{name}" for name in row)
        query = f"""
            INSERT INTO `{self.table_id}` ({columns})
            VALUES ({placeholders})
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                _query_parameter(name, value) for name, value in row.items()
            ]
        )
        self.client.query(query, job_config=job_config).result()
        return context

    def complete_run(self, context: RunContext, counts: RunCounts) -> str:
        """Reconcile counts, update the log row, and return execution status."""
        # Duplicate records are quarantined, so duplicate_record_count is a
        # diagnostic subset of quarantine_record_count and is not subtracted twice.
        difference = (
            counts.source_record_count
            - counts.loaded_record_count
            - counts.quarantine_record_count
        )

        if difference != 0:
            execution_status = "FAILED"
            resolution_status = "OPEN"
            reconciliation_status = "MISMATCH"
        elif counts.invalid_record_count > 0:
            execution_status = "PARTIAL_SUCCESS"
            resolution_status = "OPEN"
            reconciliation_status = "MATCH"
        else:
            execution_status = "SUCCESS"
            resolution_status = "NOT_REQUIRED"
            reconciliation_status = "MATCH"

        self._update_run(
            context.log_id,
            {
                **counts.__dict__,
                "record_difference": difference,
                "reconciliation_status": reconciliation_status,
                "execution_status": execution_status,
                "resolution_status": resolution_status,
                "ended_at": _utc_now(),
            },
        )
        return execution_status

    def fail_run(
        self,
        context: RunContext,
        error_code: str,
        error_message: str,
        *,
        counts: RunCounts | None = None,
        quarantine_uri: str | None = None,
    ) -> None:
        """Mark a running execution as failed while keeping the original error."""
        values: dict[str, Any] = {
            "execution_status": "FAILED",
            "resolution_status": "OPEN",
            "error_code": error_code,
            "error_message": error_message[:5000],
            "quarantine_uri": quarantine_uri,
            "ended_at": _utc_now(),
        }
        if counts is not None:
            values.update(counts.__dict__)
            values["record_difference"] = (
                counts.source_record_count
                - counts.loaded_record_count
                - counts.quarantine_record_count
            )
            values["reconciliation_status"] = "MISMATCH"

        self._update_run(
            context.log_id,
            values,
        )

    def resolve_run(
        self,
        log_id: str,
        resolved_by: str,
        resolution_note: str,
    ) -> None:
        """Mark an earlier failed or partial execution as resolved."""
        self._update_run(
            log_id,
            {
                "resolution_status": "RESOLVED",
                "resolution_note": resolution_note,
                "resolved_by": resolved_by,
                "resolved_at": _utc_now(),
            },
        )

    def _update_run(self, log_id: str, values: dict[str, Any]) -> None:
        assignments = [f"{name} = @{name}" for name in values]
        parameters = [_query_parameter(name, value) for name, value in values.items()]
        parameters.append(bigquery.ScalarQueryParameter("log_id", "STRING", log_id))

        query = f"""
            UPDATE `{self.table_id}`
            SET {', '.join(assignments)}, updated_at = CURRENT_TIMESTAMP()
            WHERE log_id = @log_id
        """
        job_config = bigquery.QueryJobConfig(query_parameters=parameters)
        self.client.query(query, job_config=job_config).result()


def _query_parameter(name: str, value: Any) -> bigquery.ScalarQueryParameter:
    if isinstance(value, datetime):
        return bigquery.ScalarQueryParameter(name, "TIMESTAMP", value)
    if isinstance(value, int):
        return bigquery.ScalarQueryParameter(name, "INT64", value)
    return bigquery.ScalarQueryParameter(name, "STRING", value)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)
