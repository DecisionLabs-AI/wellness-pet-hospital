"""HTTP entry point: serve the operations UI and expose DAG/run monitoring APIs."""

import json
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import settings
from .db import connection, decode_run, init_db, row, rows
from .pipeline.registry import CODE_FILES, DAGS, FULL_PIPELINE_ID, LEGACY_CRM_ID
from .pipeline.runner import ActiveRunError, resume_full_pipeline, resume_plan, start_run
from .storage import storage_status
from .portal import install_portal


app = FastAPI(title="Wellness Pet Data Pipeline", version="1.0.0")
install_portal(app)
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class RunRequest(BaseModel):
    load_date: str
    selected_tasks: list[str] | None = None
    parent_run_id: str | None = None


class SQLQueryRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000)
    max_rows: int = Field(default=100, ge=1, le=500)


@app.get("/api/sql/catalog")
def sql_catalog():
    from .sql_explorer import ExplorerError, catalog
    try:
        return catalog()
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/sql/query")
def sql_query(request: SQLQueryRequest):
    from .sql_explorer import ExplorerError, query
    try:
        return query(request.sql, request.max_rows)
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.get("/api/sql/sources/{zone}/dates")
def sql_source_dates(zone: str):
    from .sql_explorer import ExplorerError, source_dates
    try:
        return source_dates(zone)
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.get("/api/postgres/sql/catalog")
def postgres_catalog():
    from .postgres_explorer import catalog
    from .sql_explorer import ExplorerError
    try:
        return catalog()
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None


@app.post("/api/postgres/sql/query")
def postgres_query(request: SQLQueryRequest):
    from .postgres_explorer import query
    from .sql_explorer import ExplorerError
    try:
        return query(request.sql, request.max_rows)
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None


@app.get("/api/postgres/warehouse")
def postgres_warehouse_status():
    from .pipeline.postgres_dwh import PostgresWarehouse, PostgresWarehouseError
    try:
        return PostgresWarehouse().status()
    except PostgresWarehouseError as exc:
        raise HTTPException(503, str(exc)) from None


@app.get("/api/observability")
def data_observability():
    from .observability import evidence
    return evidence(postgres_warehouse_status())


@app.get("/api/ml-observability")
def ml_observability():
    from .ml_observability import evidence
    return evidence()


class SlaCheckRequest(BaseModel):
    load_date: str | None = None


def _sla(load_date, record):
    from datetime import date as _date
    from .sla import default_load_date, evaluate, published_queue, warehouse_reports
    load_date = load_date or default_load_date()
    try:
        if _date.fromisoformat(load_date).isoformat() != load_date:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Load date must be YYYY-MM-DD.") from None
    return evaluate(load_date, record=record, warehouse_reports=warehouse_reports, queue_reader=published_queue)


@app.get("/api/sla")
def sla_status(load_date: str | None = None):
    """Read-only SLA evaluation; records nothing."""
    return _sla(load_date, record=False)


@app.post("/api/sla/check")
def sla_check(request: SlaCheckRequest):
    """Manual SLA check: evaluates and records observation times (never arrival times)."""
    return _sla(request.load_date, record=True)


@app.get("/api/sql/sources/{zone}/catalog")
def sql_source_catalog(zone: str, load_date: str):
    from .sql_explorer import ExplorerError, source_catalog
    try:
        return source_catalog(zone, load_date)
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.get("/api/sql/sources/{zone}/preview")
def sql_source_preview(zone: str, load_date: str, entity: str):
    from .sql_explorer import ExplorerError, source_preview
    try:
        return source_preview(zone, load_date, entity)
    except ExplorerError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.on_event("startup")
def startup():
    init_db()
    with connection() as conn:
        # Preserve run IDs, task attempts and retry links from the old DAG.
        conn.execute("update pipeline_run set dag_id='wph_stg_to_sqlite' where dag_id='wph_stg_to_supabase'")
        legacy = conn.execute("select enabled from dag_state where dag_id='wph_stg_to_supabase'").fetchone()
        if legacy:
            conn.execute("insert or ignore into dag_state values ('wph_stg_to_sqlite',?)", (legacy[0],))
        # A process restart cannot resume in-memory worker threads. Close stale
        # runs explicitly so the UI never shows a permanent RUNNING state.
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        conn.execute(
            """update task_run set status='FAILED',phase='RUNNER',finished_at=?,
               message='Interrupted by application restart',error_type='InterruptedRun'
               where status in ('QUEUED','RUNNING')""",
            (now,),
        )
        conn.execute(
            """update pipeline_run set status='FAILED',finished_at=?,
               error_message='Interrupted by application restart',reconciliation_status='FAILED'
               where status in ('QUEUED','RUNNING')""",
            (now,),
        )
        conn.execute("update pipeline_run set reconciliation_status='FAILED' where status='FAILED'")
        for dag_id in DAGS:
            conn.execute("insert or ignore into dag_state(dag_id,enabled) values(?,1)", (dag_id,))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/storage/status")
def get_storage_status():
    """Verify RAW/STG access without returning credentials to the browser."""
    try:
        return {"configured": True, "zones": storage_status()}
    except Exception as exc:
        raise HTTPException(503, f"Storage connection failed: {exc}") from exc


@app.get("/api/dags")
def list_dags():
    states = {item["dag_id"]: bool(item["enabled"]) for item in rows("select * from dag_state")}
    result = []
    for dag in DAGS.values():
        if dag.dag_id == LEGACY_CRM_ID:
            continue
        last = row(
            "select * from pipeline_run where dag_id=? order by started_at desc limit 1",
            (dag.dag_id,),
        )
        recent = rows(
            "select status from pipeline_run where dag_id=? order by started_at desc limit 8",
            (dag.dag_id,),
        )
        result.append(
            {
                **dag.__dict__,
                "enabled": states.get(dag.dag_id, True),
                "last_run": decode_run(last),
                "recent": [x["status"] for x in recent],
            }
        )
    return result


@app.get("/api/warehouse")
def warehouse_status():
    """Read-only active warehouse summary; no credentials or customer rows."""
    if settings.dwh_destination == "postgres":
        result = postgres_warehouse_status()
        result["dag_id"] = "wph_stg_to_postgres"
        return result
    from contextlib import closing
    from .pipeline.sqlite_dwh import SQLiteWarehouse, warehouse_path
    from .pipeline.registry import MART_TASKS

    path = warehouse_path()
    if not path.exists():
        return {"destination": settings.dwh_destination, "path": str(path), "exists": False, "tables": []}
    store = SQLiteWarehouse.__new__(SQLiteWarehouse)
    store.path = path
    result = []
    with closing(store.connect(readonly=True)) as conn:
        for table in MART_TASKS:
            found = conn.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone()
            report = store.report(table) if found else None
            count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] if found else 0
            result.append({"table": table, "rows": count, "last_verified_load": report})
    return {"destination": "sqlite", "dag_id": "wph_stg_to_sqlite", "path": str(path), "exists": True, "tables": result}


@app.patch("/api/dags/{dag_id}")
def toggle_dag(dag_id: str, enabled: bool):
    if dag_id not in DAGS:
        raise HTTPException(404, "Unknown DAG")
    with connection() as conn:
        conn.execute("update dag_state set enabled=? where dag_id=?", (int(enabled), dag_id))
    return {"dag_id": dag_id, "enabled": enabled}


@app.post("/api/dags/{dag_id}/runs")
def run_dag(dag_id: str, request: RunRequest):
    if dag_id not in DAGS:
        raise HTTPException(404, "Unknown DAG")
    state = row("select enabled from dag_state where dag_id=?", (dag_id,))
    if state and not state["enabled"]:
        raise HTTPException(409, "DAG is paused")
    try:
        return start_run(dag_id, request.load_date, request.selected_tasks, request.parent_run_id)
    except ActiveRunError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/runs")
def list_runs(dag_id: str | None = None, limit: int = 100):
    placeholders = ",".join("?" for _ in DAGS)
    query = f"select * from pipeline_run where dag_id in ({placeholders})"
    params = list(DAGS)
    if dag_id:
        if dag_id not in DAGS:
            return []
        query += " and dag_id=?"
        params.append(dag_id)
    query += " order by started_at desc limit ?"
    params.append(min(limit, 500))
    return [decode_run(item) for item in rows(query, tuple(params))]


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    run = decode_run(row("select * from pipeline_run where run_id=?", (run_id,)))
    if not run:
        raise HTTPException(404, "Run not found")
    run["tasks"] = tasks_with_events(run_id)
    run["task_target_seconds"] = settings.monitor_task_target_seconds
    if run["dag_id"] == FULL_PIPELINE_ID:
        run["resumed_by"] = resumed_by(run_id)
    return run


def resumed_by(run_id):
    return rows("select run_id,status,started_at,finished_at from pipeline_run where dag_id=? and parent_run_id=? order by started_at",
                (FULL_PIPELINE_ID, run_id))


def tasks_with_events(run_id):
    tasks = rows("select * from task_run where run_id=? order by started_at,task_id", (run_id,))
    events = rows(
        "select e.* from task_event e join task_run t on t.task_run_id=e.task_run_id where t.run_id=? order by e.event_id",
        (run_id,),
    )
    grouped = {}
    for event in events:
        event["metadata"] = json.loads(event.pop("metadata_json") or "{}")
        grouped.setdefault(event["task_run_id"], []).append(event)
    for task in tasks:
        task["events"] = grouped.get(task["task_run_id"], [])
    return tasks


@app.get("/api/dags/{dag_id}/history")
def dag_history(dag_id: str, limit: int = 12):
    """Return recent runs with their task instances for the Airflow-style grid."""
    if dag_id not in DAGS:
        raise HTTPException(404, "Unknown DAG")
    history = []
    for item in rows(
        "select * from pipeline_run where dag_id=? order by started_at desc limit ?",
        (dag_id, min(limit, 50)),
    ):
        run = decode_run(item)
        run["tasks"] = tasks_with_events(run["run_id"])
        if dag_id == FULL_PIPELINE_ID:
            run["resumed_by"] = resumed_by(run["run_id"])
        run["task_target_seconds"] = settings.monitor_task_target_seconds
        history.append(run)
    return history


@app.post("/api/runs/{run_id}/retry")
def retry_failed(run_id: str, task_id: str | None = None):
    previous = row("select * from pipeline_run where run_id=?", (run_id,))
    if not previous:
        raise HTTPException(404, "Run not found")
    if previous["dag_id"] == FULL_PIPELINE_ID:
        raise HTTPException(409, "Open the failed child run to retry it separately, or run the full pipeline again.")
    failed = rows(
        "select task_id from task_run where run_id=? and status in ('FAILED','BLOCKED')", (run_id,)
    )
    tasks = [task_id] if task_id else [item["task_id"] for item in failed]
    if not tasks:
        raise HTTPException(409, "No failed task to retry")
    if previous["dag_id"] == LEGACY_CRM_ID:
        raise HTTPException(409, "Historical DAG; run scoring or daily Ops instead.")
    try:
        return start_run(previous["dag_id"], previous["load_date"], tasks, run_id)
    except ActiveRunError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class ProcessingModeRequest(BaseModel):
    processing_mode: str
    apply_to_dags: list[str] | None = None


@app.get("/api/settings")
def read_settings():
    from .pipeline.processing_mode import get_processing_mode
    return get_processing_mode()


@app.put("/api/settings")
def update_settings(body: ProcessingModeRequest, request: Request):
    """Data Platform role only (portal middleware). Applies to runs queued after this change."""
    from .pipeline.processing_mode import set_processing_mode
    identity = getattr(request.state, "identity", None)
    try:
        return set_processing_mode(body.processing_mode, identity[0] if identity else "unknown", body.apply_to_dags)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/runs/{run_id}/resume")
def resume_status(run_id: str):
    """Recovery status of a failed full-pipeline run: child retries, 18-file STG readiness and the resume plan."""
    if not row("select 1 from pipeline_run where run_id=?", (run_id,)):
        raise HTTPException(404, "Run not found")
    try:
        return resume_plan(run_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: str):
    """Resume a failed full pipeline from its failed stage as a new linked run (the failed run is preserved)."""
    if not row("select 1 from pipeline_run where run_id=?", (run_id,)):
        raise HTTPException(404, "Run not found")
    try:
        return resume_full_pipeline(run_id)
    except ActiveRunError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/runs/{run_id}/tasks/{task_id}/retry")
def retry_task(run_id: str, task_id: str):
    """Re-run one task, including a successful task whose source file was corrected."""
    previous = row("select * from pipeline_run where run_id=?", (run_id,))
    if not previous:
        raise HTTPException(404, "Run not found")
    if previous["dag_id"] == FULL_PIPELINE_ID:
        raise HTTPException(409, "Open the child run to retry it separately.")
    if task_id not in DAGS[previous["dag_id"]].tasks:
        raise HTTPException(404, "Unknown task")
    if previous["dag_id"] == LEGACY_CRM_ID:
        raise HTTPException(409, "Historical DAG; run scoring or daily Ops instead.")
    try:
        return start_run(previous["dag_id"], previous["load_date"], [task_id], run_id)
    except ActiveRunError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/dags/{dag_id}/code")
def get_code(dag_id: str):
    if dag_id not in CODE_FILES:
        raise HTTPException(404, "Code not found")
    path = Path(__file__).parent.parent / CODE_FILES[dag_id]
    return {"dag_id": dag_id, "path": CODE_FILES[dag_id], "code": path.read_text(encoding="utf-8")}


@app.get("/api/monitoring")
def monitoring(
    dag_id: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    load_date: str | None = None,
    history_scope: str = "load_date",
    history_limit: int = 10,
    date_scope: str = "single",
):
    """Inclusive load-date range; retain all attempts, resolve per data date only."""
    if date_scope not in {"single", "range"}:
        raise HTTPException(400, "Unknown date scope")
    for name, value in (("From", date_from), ("To", date_to), ("Load date", load_date)):
        if value is not None:
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                raise HTTPException(400, f"{name} must be a valid YYYY-MM-DD date")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(400, "From date must be on or before To date")
    range_mode = date_scope == "range" or bool(date_from or date_to)
    if range_mode and load_date:
        raise HTTPException(400, "Use From / To or Load date, not both")
    placeholders = ",".join("?" for _ in DAGS)
    filters, params = [f"r.dag_id in ({placeholders})"], list(DAGS)
    if dag_id:
        if dag_id not in DAGS:
            raise HTTPException(404, "Unknown DAG")
        filters.append("r.dag_id=?")
        params.append(dag_id)
    available_dates = rows(
        "select distinct r.load_date from pipeline_run r where "
        + " and ".join(filters) + " order by r.load_date desc", tuple(params)
    )
    if date_from:
        filters.append("r.load_date>=?")
        params.append(date_from)
    if date_to:
        filters.append("r.load_date<=?")
        params.append(date_to)
    if history_scope not in {"all", "load_date"}:
        raise HTTPException(400, "Unknown history scope")
    history_limit = max(1, min(history_limit, 50))
    history_filters, history_params = list(filters), list(params)
    dates = rows(
        "select distinct r.load_date from pipeline_run r where "
        + " and ".join(filters)
        + " order by r.load_date desc",
        tuple(params),
    )
    selected_date = (date_from if date_from and date_from == date_to else None) if range_mode else (
        load_date or (dates[0]["load_date"] if dates else None)
    )
    if selected_date and not range_mode:
        filters.append("r.load_date=?")
        params.append(selected_date)
    where = " where " + " and ".join(filters)
    runs_data = [
        decode_run(x)
        for x in rows(
            "select r.* from pipeline_run r" + where + " order by r.started_at desc",
            tuple(params),
        )
    ]
    latest_by_date = {}
    for item in runs_data:
        latest_by_date.setdefault((item["dag_id"], item["load_date"]), item)
    # Apply status only after selecting the latest run, never call an older
    # historical failure the current result of a DAG that has since succeeded.
    if status:
        latest_by_date = {
            key: value for key, value in latest_by_date.items() if value["status"] == status
        }
        runs_data = [item for item in runs_data if (item["dag_id"], item["load_date"]) in latest_by_date]
    latest_by_dag = {}
    for item in runs_data:
        latest_by_dag.setdefault(item["dag_id"], item)
    visible_dags = [key for key in DAGS if not dag_id or key == dag_id]
    if status:
        visible_dags = list(latest_by_dag)
    task_history = rows(
        "select t.*,r.dag_id,r.load_date,r.started_at as run_started_at from task_run t "
        "join pipeline_run r on r.run_id=t.run_id"
        + where
        + " order by r.started_at desc,t.started_at desc",
        tuple(params),
    )
    if status:
        task_history = [task for task in task_history if (task["dag_id"], task["load_date"]) in latest_by_date]
    effective = {}
    for task in task_history:
        if task["dag_id"] in visible_dags:
            effective.setdefault((task["dag_id"], task["load_date"], task["task_id"]), task)
    current_tasks = list(effective.values())
    for run in latest_by_dag.values():
        run["tasks"] = [task for task in task_history if task["run_id"] == run["run_id"]]
    alerts = [
        task
        for task in current_tasks
        if task["status"] in {"FAILED", "BLOCKED"} and not task["resolved_at"]
    ]
    # Preserve every failure event in the log. Resolution is a display state;
    # historical task statuses/messages are never overwritten or deleted.
    alert_history = []
    for task in task_history:
        if task["dag_id"] not in visible_dags or task["status"] not in {"FAILED", "BLOCKED"}:
            continue
        latest = effective[(task["dag_id"], task["load_date"], task["task_id"])]
        if task["resolved_at"] or latest["status"] in {"SUCCESS", "SKIPPED"}:
            resolution = "RESOLVED"
        elif latest["task_run_id"] == task["task_run_id"]:
            resolution = "ACTIVE"
        elif latest["status"] in {"QUEUED", "RUNNING"}:
            resolution = "RETRYING"
        else:
            resolution = "SUPERSEDED"
        alert_history.append(
            {
                **task,
                "resolution": resolution,
                "latest_status": latest["status"],
                "latest_run_id": latest["run_id"],
            }
        )
    reconciliation = latest_by_dag.get("wph_raw_to_stg") or {}
    # Historical charts can cross data dates without changing the health snapshot.
    chart_filters = history_filters if history_scope == "all" and not range_mode else filters
    chart_params = history_params if history_scope == "all" and not range_mode else params
    history_runs = []
    for key in visible_dags:
        history_runs.extend(
            decode_run(item)
            for item in rows(
                "select r.* from pipeline_run r where "
                + " and ".join(chart_filters)
                + " and r.dag_id=? order by r.started_at desc limit ?",
                (*chart_params, key, history_limit),
            )
        )
    history_runs.sort(key=lambda item: item["started_at"], reverse=True)
    history_ids = [item["run_id"] for item in history_runs]
    chart_tasks = (
        rows(
            "select t.*,r.dag_id,r.load_date,r.started_at as run_started_at from task_run t "
            "join pipeline_run r on r.run_id=t.run_id where t.run_id in ("
            + ",".join("?" for _ in history_ids)
            + ") order by r.started_at desc,t.started_at desc",
            tuple(history_ids),
        )
        if history_ids
        else []
    )
    # Keep untimed terminal attempts as N/A; never fabricate historical durations.
    duration_history = []
    for task in chart_tasks:
        if task["dag_id"] not in visible_dags or task["status"] not in {
            "SUCCESS",
            "FAILED",
            "SKIPPED",
        }:
            continue
        duration_history.append(
            {
                key: task[key]
                for key in (
                    "dag_id",
                    "run_id",
                    "task_id",
                    "status",
                    "started_at",
                    "run_started_at",
                    "duration_ms",
                    "attempt",
                    "load_date",
                )
            }
        )
    return {
        "date_scope": "range" if range_mode else "single",
        "date_from": date_from,
        "date_to": date_to,
        "matched_load_dates": [item["load_date"] for item in dates],
        "selected_load_date": selected_date,
        "available_load_dates": [item["load_date"] for item in available_dates],
        "visible_dags": visible_dags,
        "runs": [run for run in runs_data if run["dag_id"] in visible_dags][:100],
        "latest_by_dag": latest_by_dag,
        "current_tasks": current_tasks,
        "task_duration_history": duration_history,
        "history_runs": history_runs,
        "history_scope": history_scope,
        "history_limit": history_limit,
        "tasks_by_dag": {key: list(DAGS[key].tasks) for key in visible_dags},
        "task_counts": {
            "queued": sum(task["status"] == "QUEUED" for task in current_tasks),
            "running": sum(task["status"] == "RUNNING" for task in current_tasks),
            "success": sum(task["status"] in {"SUCCESS", "SKIPPED"} for task in current_tasks),
            "failed": sum(task["status"] == "FAILED" for task in current_tasks),
            "blocked": sum(task["status"] == "BLOCKED" for task in current_tasks),
            "skipped": sum(task["status"] == "SKIPPED" for task in current_tasks),
        },
        "active_alerts": alerts,
        "alert_history": alert_history,
        "reconciliation": {
            "source": reconciliation.get("source_rows", 0),
            "loaded": reconciliation.get("loaded_rows", 0),
            "rejected": reconciliation.get("rejected_rows", 0),
            "status": reconciliation.get("reconciliation_status", "NOT_RUN"),
        },
        "sla_seconds": settings.sla_seconds,
        "target_seconds": settings.monitor_target_seconds,
        "task_target_seconds": settings.monitor_task_target_seconds,
    }
