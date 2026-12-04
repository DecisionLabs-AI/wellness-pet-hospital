"""SQLite audit store for DAG state, pipeline runs and task attempts."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from .config import settings


DB_PATH = Path(settings.data_dir) / "operations.db"


@contextmanager
def connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with connection() as conn:
        conn.executescript(
            """
            create table if not exists dag_state (
              dag_id text primary key, enabled integer not null default 1
            );
            create table if not exists pipeline_run (
              run_id text primary key, parent_run_id text, batch_id text not null,
              dag_id text not null, load_date text not null, status text not null,
              started_at text not null, finished_at text, duration_ms integer,
              source_rows integer not null default 0, loaded_rows integer not null default 0,
              rejected_rows integer not null default 0, reconciliation_status text,
              error_message text, metadata_json text not null default '{}'
            );
            create table if not exists task_run (
              task_run_id text primary key, run_id text not null, parent_task_run_id text,
              task_id text not null, status text not null, phase text,
              started_at text not null, finished_at text, duration_ms integer,
              source_rows integer not null default 0, loaded_rows integer not null default 0,
              rejected_rows integer not null default 0, checksum text, attempt integer not null default 1,
              source_path text, target_path text, quarantine_path text,
              message text, error_type text, stack_trace text, resolved_at text,
              foreign key(run_id) references pipeline_run(run_id)
            );
            create index if not exists ix_pipeline_run_dag_started on pipeline_run(dag_id, started_at desc);
            create index if not exists ix_task_run_run on task_run(run_id, task_id);
            create table if not exists task_event (
              event_id integer primary key autoincrement,
              task_run_id text not null, phase text not null, status text not null,
              occurred_at text not null, duration_ms integer, message text,
              metadata_json text not null default '{}',
              foreign key(task_run_id) references task_run(task_run_id)
            );
            create index if not exists ix_task_event_task on task_event(task_run_id,event_id);
            -- SLA observations made by manual SLA checks. These are observation times, never arrival times.
            create table if not exists sla_observation (
              load_date text not null, subject text not null,
              first_complete_at text, last_incomplete_at text,
              primary key(load_date, subject)
            );
            -- Global platform settings (single source of truth), e.g. processing_mode. Changed only by the platform role.
            create table if not exists platform_setting (
              key text primary key, value text not null, updated_at text, updated_by text
            );
            """
        )


def utc_now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def task_step(task_run_id, phase):
    """Append real step boundaries. Callers supply counts, never source row values."""

    def append(status, duration_ms=None, message=None, metadata=None):
        with connection() as conn:
            conn.execute(
                "insert into task_event(task_run_id,phase,status,occurred_at,duration_ms,message,metadata_json) values(?,?,?,?,?,?,?)",
                (
                    task_run_id,
                    phase,
                    status,
                    utc_now(),
                    duration_ms,
                    message,
                    json.dumps(metadata or {}),
                ),
            )

    append("STARTED")
    start, metadata = perf_counter(), {}
    try:
        yield metadata
    except Exception as exc:
        append("FAILED", int((perf_counter() - start) * 1000), type(exc).__name__, metadata)
        raise
    else:
        append(
            "FAILED" if metadata.get("outcome") == "FILE_REJECTED" else "SUCCESS",
            int((perf_counter() - start) * 1000),
            metadata=metadata,
        )


def rows(query, params=()):
    with connection() as conn:
        return [dict(row) for row in conn.execute(query, params).fetchall()]


def row(query, params=()):
    result = rows(query, params)
    return result[0] if result else None


def decode_run(item):
    if not item:
        return item
    item = dict(item)
    item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
    return item
