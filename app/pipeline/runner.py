"""Execute registered tasks and persist status, retry lineage and reconciliation."""

import hashlib
import json
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from time import perf_counter
from threading import Lock

from ..db import connection, row, rows, task_step, utc_now
from ..storage import storage_backend
from .processing_mode import AFFECTED_DAGS as MODE_DAGS, FORCE, effective_mode, get_processing_mode
from .registry import DAGS, FULL_PIPELINE_ID, FULL_PIPELINE_STEPS, LEGACY_CRM_ID, RAW_ENTITIES, SCORE_ID, OPS_ID
from .tasks import raw_to_stg, stg_to_dwh


EXECUTOR = ThreadPoolExecutor(max_workers=4)
START_LOCK = Lock()
RAW_DAG_ID = "wph_raw_to_stg"
# Bounded file-level parallelism for RAW → STG (Drive API quota friendly).
RAW_TO_STG_MAX_WORKERS = 3
# Downstream DAGs that may only start once the date's whole STG batch is verified.
STG_GATED_DAGS = ("wph_stg_to_postgres", OPS_ID)
DONE = {"SUCCESS", "SKIPPED"}


class ActiveRunError(RuntimeError):
    """Raised when the same DAG/load date already has an active run."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        super().__init__(f"Conflicting run already in progress: {run_id}.")


WAREHOUSE_DAGS = ("wph_stg_to_sqlite", "wph_stg_to_postgres", LEGACY_CRM_ID, SCORE_ID, OPS_ID)


def start_run(
    dag_id: str,
    load_date: str,
    selected_tasks: list[str] | None = None,
    parent_run_id: str | None = None,
):
    with START_LOCK:
        return _queue_run(dag_id, load_date, selected_tasks, parent_run_id)


def _queue_run(dag_id, load_date, selected_tasks, parent_run_id, *, orchestrator_id=None):
    dag = DAGS[dag_id]
    if dag_id == FULL_PIPELINE_ID and (selected_tasks is not None or parent_run_id):
        raise ValueError("Run the full pipeline from its Run button, or retry the failed child DAG separately.")
    if dag_id == FULL_PIPELINE_ID:
        try:
            if date.fromisoformat(load_date).isoformat() != load_date:
                raise ValueError
        except ValueError as exc:
            raise ValueError("Load date must be a valid date in YYYY-MM-DD format.") from exc
    if dag_id == LEGACY_CRM_ID:
        raise ValueError("Historical DAG; use the scoring or daily Ops DAG.")
    if dag_id in (SCORE_ID, OPS_ID) and date.fromisoformat(load_date).isoformat() != load_date:
        raise ValueError("Invalid load date.")
    requested = set(selected_tasks or dag.tasks)
    tasks = [task for task in dag.tasks if task in requested]
    if not tasks:
        raise ValueError("Select at least one valid task")
    if dag_id in STG_GATED_DAGS:
        batch = verify_stg_batch(load_date)
        if not batch["complete"]:
            shown = "; ".join(batch["problems"][:5])
            more = len(batch["problems"]) - 5
            raise ValueError(
                f"Cannot run {dag_id}: the STG batch for {load_date} is not verified and complete "
                f"({shown}{f'; {more} more' if more > 0 else ''}). Complete RAW → STG first."
            )
    run_id = f"{dag_id}__{load_date}__{uuid.uuid4().hex[:8]}"
    batch_id = run_id
    with connection() as conn:
        if dag_id == FULL_PIPELINE_ID or dag_id in (*FULL_PIPELINE_STEPS, *WAREHOUSE_DAGS):
            reserved = conn.execute(
                "select run_id from pipeline_run where dag_id=? and status in ('QUEUED','RUNNING')",
                (FULL_PIPELINE_ID,),
            ).fetchone()
            if reserved and reserved["run_id"] != orchestrator_id:
                raise ActiveRunError(reserved["run_id"])
        if dag_id == FULL_PIPELINE_ID:
            _full_pipeline_start_guards(conn, load_date)
        if orchestrator_id:
            state = conn.execute("select enabled from dag_state where dag_id=?", (dag_id,)).fetchone()
            if state and not state["enabled"]:
                raise ValueError(f"Child DAG is paused: {dag_id}")
        if dag_id in WAREHOUSE_DAGS:
            publishing = conn.execute(
                "SELECT run_id FROM pipeline_run WHERE dag_id IN (?,?,?,?,?) AND status IN ('QUEUED','RUNNING') LIMIT 1", WAREHOUSE_DAGS
            ).fetchone()
            if publishing:
                raise ActiveRunError(publishing["run_id"])
        if dag_id == RAW_DAG_ID:
            # Never rewrite STG files while PostgreSQL is queued to read or reading them.
            consumer = conn.execute(
                "select run_id from pipeline_run where dag_id='wph_stg_to_postgres' and load_date=? and status in ('QUEUED','RUNNING') limit 1",
                (load_date,),
            ).fetchone()
            if consumer:
                raise ActiveRunError(consumer["run_id"])
        active = conn.execute(
            "select run_id from pipeline_run where dag_id=? and load_date=? and status in ('QUEUED','RUNNING') limit 1",
            (dag_id, load_date),
        ).fetchone()
        if active:
            raise ActiveRunError(active["run_id"])
        queued_at = utc_now()
        metadata = {"selected_tasks": tasks, **({"orchestrator_run_id": orchestrator_id} if orchestrator_id else {})}
        if dag_id in MODE_DAGS:
            # Captured now, so a settings change never alters a queued/running run. Children of the full pipeline
            # (RAW → STG, STG → PostgreSQL, CRM Daily Ops) inherit their parent's captured mode.
            metadata["processing_mode"] = _captured_mode(conn, orchestrator_id, dag_id)
        conn.execute(
            "insert into pipeline_run(run_id,parent_run_id,batch_id,dag_id,load_date,status,started_at,metadata_json) values(?,?,?,?,?,'QUEUED',?,?)",
            (
                run_id,
                parent_run_id,
                batch_id,
                dag_id,
                load_date,
                queued_at,
                json.dumps(metadata),
            ),
        )
        conn.executemany(
            """insert into task_run(task_run_id,run_id,parent_task_run_id,task_id,status,phase,started_at,attempt)
               values(?,?,?,?,'QUEUED','QUEUED',?,?)""",
            [
                (
                    f"{run_id}__{task_id}",
                    run_id,
                    f"{parent_run_id}__{task_id}" if parent_run_id else None,
                    task_id,
                    queued_at,
                    _next_attempt(conn, parent_run_id, task_id),
                )
                for task_id in tasks
            ],
        )
    if not orchestrator_id:
        EXECUTOR.submit(_execute_run, run_id, dag_id, load_date, tasks, parent_run_id)
    return {
        "run_id": run_id,
        "dag_id": dag_id,
        "load_date": load_date,
        "tasks": tasks,
        "status": "QUEUED",
    }


def _captured_mode(conn, orchestrator_id=None, dag_id=FULL_PIPELINE_ID):
    """Effective mode for a run being queued: a full-pipeline child inherits the parent's captured mode;
    otherwise the DAG's own effective mode from Settings (Force only if selected AND the DAG is checked)."""
    if orchestrator_id:
        parent = conn.execute("select metadata_json from pipeline_run where run_id=?", (orchestrator_id,)).fetchone()
        mode = json.loads((parent[0] if parent else None) or "{}").get("processing_mode")
        if mode:
            return mode
    return effective_mode(get_processing_mode(conn), dag_id)


def _run_mode(run_id):
    stored = row("select metadata_json from pipeline_run where run_id=?", (run_id,))
    return json.loads((stored or {}).get("metadata_json") or "{}").get("processing_mode") or "INCREMENTAL"


def _full_pipeline_start_guards(conn, load_date):
    """Shared by a new full-pipeline run and a resume: nothing that writes STG or the warehouse may be active."""
    reserved = conn.execute(
        "select run_id from pipeline_run where dag_id=? and status in ('QUEUED','RUNNING')", (FULL_PIPELINE_ID,)
    ).fetchone()
    if reserved:
        raise ActiveRunError(reserved["run_id"])
    blocked = conn.execute(
        """select run_id from pipeline_run where status in ('QUEUED','RUNNING')
           and (dag_id in (?,?,?,?,?) or (dag_id=? and load_date=?)) limit 1""",
        (*WAREHOUSE_DAGS, FULL_PIPELINE_STEPS[0], load_date),
    ).fetchone()
    if blocked:
        raise ActiveRunError(blocked["run_id"])
    for child in FULL_PIPELINE_STEPS:
        state = conn.execute("select enabled from dag_state where dag_id=?", (child,)).fetchone()
        if state and not state["enabled"]:
            raise ValueError(f"Cannot run full pipeline: {child} is paused.")


# ---------------------------------------------------------------------------------------------------------------
# Resume a failed full-pipeline run after its failed child was recovered separately (e.g. a RAW → STG retry).
# The failed run is never modified: a resume is a NEW full-pipeline run whose parent_run_id is the failed run.
# Completed stages are reused only when their outputs are still verified; the rest run through the normal child
# DAGs and their own gates (STG batch readiness, keyed upsert in one transaction, CRM queue window checks).
# Model scoring is never part of the plan.

def _recovery_runs(conn, child_run_id):
    """Child retries descending from the original child run (retry lineage via parent_run_id), oldest first."""
    if not child_run_id:
        return []
    return [dict(r) for r in conn.execute(
        """with recursive chain(run_id) as (
               select run_id from pipeline_run where parent_run_id=?
               union select p.run_id from pipeline_run p join chain c on p.parent_run_id=c.run_id)
           select r.run_id,r.dag_id,r.status,r.started_at,r.finished_at,r.parent_run_id from pipeline_run r
           where r.run_id in (select run_id from chain) order by r.started_at""", (child_run_id,)).fetchall()]


def resume_plan(run_id, *, check_stg=True):
    """Explain whether a failed full-pipeline run can be resumed, and which stages would be reused or run."""
    with connection() as conn:
        run = conn.execute("select * from pipeline_run where run_id=?", (run_id,)).fetchone()
        if not run or run["dag_id"] != FULL_PIPELINE_ID:
            raise ValueError("Only a full-pipeline run can be resumed.")
        run = dict(run)
        steps = {t["task_id"]: dict(t) for t in conn.execute(
            "select task_id,status,target_path,finished_at,message from task_run where run_id=?", (run_id,))}
        latest = conn.execute(
            "select run_id from pipeline_run where dag_id=? and load_date=? order by started_at desc, run_id desc limit 1",
            (FULL_PIPELINE_ID, run["load_date"])).fetchone()
        resumed_by = [dict(r) for r in conn.execute(
            "select run_id,status,started_at,finished_at from pipeline_run where dag_id=? and parent_run_id=? order by started_at",
            (FULL_PIPELINE_ID, run_id))]
        failed_step = next((step for step in FULL_PIPELINE_STEPS if (steps.get(step) or {}).get("status") != "SUCCESS"), None)
        recovery = _recovery_runs(conn, (steps.get(failed_step) or {}).get("target_path")) if failed_step else []
        latest_raw_finish = conn.execute(
            """select max(t.finished_at) from task_run t join pipeline_run r on r.run_id=t.run_id
               where r.dag_id=? and r.load_date=? and t.status in ('SUCCESS','SKIPPED')""",
            (RAW_DAG_ID, run["load_date"])).fetchone()[0]
        postgres_child = (steps.get(FULL_PIPELINE_STEPS[1]) or {}).get("target_path")
        postgres_run = conn.execute("select status,finished_at from pipeline_run where run_id=?", (postgres_child,)).fetchone() if postgres_child else None
    reasons = []
    if run["status"] != "FAILED":
        reasons.append(f"Run is {run['status']}; only a FAILED full-pipeline run can be resumed.")
    if latest and latest["run_id"] != run_id:
        reasons.append(f"A newer full-pipeline run exists for {run['load_date']}: {latest['run_id']}. Resume the newest run instead.")
    stages = []
    for step in FULL_PIPELINE_STEPS:
        original = steps.get(step) or {}
        if step == RAW_DAG_ID:
            reuse = True  # Never re-run RAW → STG here: the batch gate below decides whether STG can be used.
            reason = ("Completed in the original run" if original.get("status") == "SUCCESS"
                      else "Recovered by child retry" if any(r["status"] == "SUCCESS" for r in recovery)
                      else "No successful child retry recorded; STG batch must still verify")
            child = next((r["run_id"] for r in reversed(recovery) if r["status"] == "SUCCESS"), original.get("target_path"))
        elif step == FULL_PIPELINE_STEPS[1]:
            stg_unchanged = bool(postgres_run and postgres_run["status"] == "SUCCESS" and latest_raw_finish
                                 and postgres_run["finished_at"] and latest_raw_finish <= postgres_run["finished_at"])
            reuse = original.get("status") == "SUCCESS" and stg_unchanged
            reason = ("Committed in the original run; STG unchanged since" if reuse
                      else "STG changed after the original load; reload (keyed upsert)" if original.get("status") == "SUCCESS"
                      else "Not completed in the original run")
            child = postgres_child if reuse else None
        else:
            reuse = original.get("status") == "SUCCESS" and stages[-1]["action"] == "REUSE"
            reason = "Completed in the original run" if reuse else "Not completed in the original run"
            child = original.get("target_path") if reuse else None
        stages.append({"step": step, "original_status": original.get("status"), "action": "REUSE" if reuse else "RUN",
                       "reason": reason, "child_run_id": child})
    if all(stage["action"] == "REUSE" for stage in stages):
        reasons.append("Every stage already completed; nothing to resume.")
    batch = None
    if check_stg and not reasons:
        # Quick audit-log pre-check first: if a file's latest attempt already failed, the batch cannot be complete,
        # so skip reading 36 files from storage. Otherwise run the full checksum verification (unchanged).
        _, _, audit_problems = _audit_batch(run["load_date"])
        started = perf_counter()
        batch = {"complete": False, "problems": audit_problems} if audit_problems else verify_stg_batch(run["load_date"])
        batch["storage_checked"] = not audit_problems
        batch["check_ms"] = int((perf_counter() - started) * 1000)
        if not batch["complete"]:
            shown = "; ".join(batch["problems"][:5])
            more = len(batch["problems"]) - 5
            reasons.append(f"STG batch for {run['load_date']} is not verified and complete ({shown}{f'; {more} more' if more > 0 else ''}). "
                           "Retry the failed RAW → STG files first.")
    return {
        "run_id": run_id, "load_date": run["load_date"], "status": run["status"], "resumable": not reasons,
        "reasons": reasons, "failed_step": failed_step, "stages": stages, "recovery_runs": recovery,
        "resumed_by": resumed_by,
        "stg_batch": None if batch is None else {"complete": batch["complete"], "problems": batch["problems"][:20],
                                                 "storage_checked": batch["storage_checked"], "check_ms": batch["check_ms"],
                                                 "verified_files": len(RAW_ENTITIES) - len(batch["problems"]) if batch["complete"] else
                                                 sum(1 for e in RAW_ENTITIES if not any(p.startswith(e + ":") for p in batch["problems"])),
                                                 "required_files": len(RAW_ENTITIES)},
    }


def resume_full_pipeline(run_id):
    """Queue a resume of a failed full-pipeline run. Raises ValueError (not ready) or ActiveRunError (busy)."""
    plan = resume_plan(run_id)  # Includes the 18-file STG checksum verification (outside the lock: Drive I/O).
    if not plan["resumable"]:
        raise ValueError(" ".join(plan["reasons"]))
    load_date = plan["load_date"]
    with START_LOCK:
        with connection() as conn:
            _full_pipeline_start_guards(conn, load_date)
            # Re-check under the lock: no duplicate resume, and the failed run is still the newest for the date.
            latest = conn.execute(
                "select run_id from pipeline_run where dag_id=? and load_date=? order by started_at desc, run_id desc limit 1",
                (FULL_PIPELINE_ID, load_date)).fetchone()
            if latest["run_id"] != run_id:
                raise ActiveRunError(latest["run_id"])
            new_id = f"{FULL_PIPELINE_ID}__{load_date}__{uuid.uuid4().hex[:8]}"
            queued_at = utc_now()
            metadata = {"selected_tasks": list(FULL_PIPELINE_STEPS), "resume_of": run_id,
                        "processing_mode": _captured_mode(conn),
                        "processing_mode_note": "Resume reuses the verified STG batch; RAW → STG is not re-run.",
                        "resume_plan": [{k: stage[k] for k in ("step", "action", "reason", "child_run_id")} for stage in plan["stages"]],
                        "recovery_runs": [r["run_id"] for r in plan["recovery_runs"]],
                        "stg_batch_verified_at_queue": plan["stg_batch"]}
            conn.execute(
                "insert into pipeline_run(run_id,parent_run_id,batch_id,dag_id,load_date,status,started_at,metadata_json) values(?,?,?,?,?,'QUEUED',?,?)",
                (new_id, run_id, new_id, FULL_PIPELINE_ID, load_date, queued_at, json.dumps(metadata)))
            conn.executemany(
                """insert into task_run(task_run_id,run_id,parent_task_run_id,task_id,status,phase,started_at,attempt)
                   values(?,?,?,?,'QUEUED','QUEUED',?,?)""",
                [(f"{new_id}__{step}", new_id, f"{run_id}__{step}", step, queued_at, _next_attempt(conn, run_id, step))
                 for step in FULL_PIPELINE_STEPS])
    EXECUTOR.submit(_execute_run, new_id, FULL_PIPELINE_ID, load_date, list(FULL_PIPELINE_STEPS), run_id)
    return {"run_id": new_id, "dag_id": FULL_PIPELINE_ID, "load_date": load_date, "status": "QUEUED",
            "resume_of": run_id, "stages": metadata["resume_plan"]}


def _execute_run(run_id, dag_id, load_date, tasks, parent_run_id):
    started = perf_counter()
    try:
        with connection() as conn:
            conn.execute("update pipeline_run set status='RUNNING' where run_id=?", (run_id,))
        if dag_id == FULL_PIPELINE_ID:
            _execute_full_pipeline(run_id, load_date, started)
            return
        verified_stg = {}
        if dag_id in STG_GATED_DAGS:
            # Re-check at execution time, not only when queued (full checksum verification of all 18 files).
            batch, verified_stg = _verify_stg_batch(load_date)
            if not batch["complete"]:
                raise ValueError("STG batch is no longer verified and complete: " + "; ".join(batch["problems"][:5]))
        results = []
        completed = set()
        dwh_context = None
        if dag_id == "wph_stg_to_postgres":
            from .postgres_dwh import PostgresCurrentDwh
            # Prepare from the exact STG bytes this execution-time check verified (no second download).
            dwh_context = PostgresCurrentDwh(storage_backend("stg"), load_date, force=_run_mode(run_id) == FORCE,
                                             verified_sources=verified_stg)
            _merge_run_metadata(run_id, {"stg_source": {
                "mode": "verified_batch_reuse", "files": len(verified_stg),
                "checksums": {entity: entry["checksum"] for entity, entry in sorted(verified_stg.items())}}})
        if dag_id == SCORE_ID:
            from .tasks.dwh_to_crm import CrmRunContext
            dwh_context = CrmRunContext(run_id, load_date, parent_run_id)
        if dag_id == "wph_stg_to_sqlite":
            destination = stg_to_dwh.settings.dwh_destination.lower()
            if destination == "postgres":
                raise ValueError("Use wph_stg_to_postgres for PostgreSQL. The SQLite DAG never silently switches destinations.")
            if destination == "sqlite":
                from .sqlite_dwh import SQLiteCurrentDwh
                dwh_context = SQLiteCurrentDwh(storage_backend("stg"), load_date)
            elif destination != "supabase":
                dwh_context = stg_to_dwh.CurrentDwh(storage_backend("stg"), storage_backend("mart"), load_date)
        if dag_id == RAW_DAG_ID:
            _execute_raw_to_stg(run_id, load_date, tasks, parent_run_id, started)
            return
        for task_id in tasks:
            blocked = [
                dep
                for dep in DAGS[dag_id].dependencies.get(task_id, ())
                if dep in tasks and dep not in completed
            ]
            if blocked:
                result = _blocked_task(run_id, task_id, blocked)
            else:
                result = _execute_task(run_id, dag_id, task_id, load_date, parent_run_id, dwh_context)
            results.append(result)
            if result["status"] in {"SUCCESS", "SKIPPED"}:
                completed.add(task_id)
        if dag_id == "wph_stg_to_postgres":
            _commit_postgres(run_id, dwh_context, results, started)
        elif (dag_id == "wph_stg_to_sqlite" and stg_to_dwh.settings.dwh_destination.lower() == "sqlite"
                and results and all(r["status"] in {"SUCCESS", "SKIPPED"} for r in results)):
            _backup_completed_warehouse(run_id, results, started)
        else:
            _finish_run(run_id, dag_id, results, started)
    except Exception as exc:
        # Never leave a run eternally RUNNING when Drive, auth or runner code
        # raises outside an individual task boundary.
        message = f"Runner failed before completion: {exc}"
        now = utc_now()
        with connection() as conn:
            conn.execute(
                """update task_run set status='FAILED',phase='RUNNER',finished_at=?,message=?,
                   error_type=?,stack_trace=? where run_id=? and status in ('QUEUED','RUNNING')""",
                (now, message, type(exc).__name__, traceback.format_exc(limit=8), run_id),
            )
        results = rows(
            "select task_run_id,task_id,status,message,duration_ms,source_rows,loaded_rows,rejected_rows from task_run where run_id=?",
            (run_id,),
        )
        _finish_run(run_id, dag_id, results, started)


def _execute_full_pipeline(run_id, load_date, started):
    results = []
    failed_step = None
    stored = row("select metadata_json from pipeline_run where run_id=?", (run_id,))
    plan = {stage["step"]: stage for stage in json.loads((stored or {}).get("metadata_json") or "{}").get("resume_plan", [])}
    for child in FULL_PIPELINE_STEPS:
        if failed_step:
            results.append(_blocked_task(run_id, child, [failed_step]))
            continue
        if plan.get(child, {}).get("action") == "REUSE":
            results.append(_reuse_stage(run_id, child, load_date, plan[child]))
            if results[-1]["status"] != "SKIPPED":
                failed_step = child
            continue
        task_id = f"{run_id}__{child}"
        child_run_id = None
        step_started = perf_counter()
        with connection() as conn:
            conn.execute("update task_run set status='RUNNING',phase='ORCHESTRATION',started_at=? where task_run_id=?", (utc_now(), task_id))
        try:
            with START_LOCK:
                queued = _queue_run(child, load_date, None, None, orchestrator_id=run_id)
            child_run_id = queued["run_id"]
            with connection() as conn:
                conn.execute("update task_run set target_path=? where task_run_id=?", (child_run_id, task_id))
            # Execute inline: never block a worker waiting for the same worker pool.
            _execute_run(child_run_id, child, load_date, queued["tasks"], None)
            child_run = row("select status,error_message from pipeline_run where run_id=?", (child_run_id,))
            if not child_run or child_run["status"] != "SUCCESS":
                raise RuntimeError((child_run or {}).get("error_message") or f"{child} did not succeed.")
            status, message, error_type = "SUCCESS", f"{child} completed successfully.", None
            if child == OPS_ID:
                publication = json.loads(row("select metadata_json from pipeline_run where run_id=?", (child_run_id,))["metadata_json"] or "{}").get("crm_publication")
                if publication:
                    # A valid historical result that is not activated is still a successful pipeline.
                    message = f"{child} completed successfully · Publication: {publication['publication']}"
                    _merge_run_metadata(run_id, {"crm_publication": publication})
        except Exception as exc:
            failed_step = child
            status, message, error_type = "FAILED", f"{child}: {exc}", type(exc).__name__
        elapsed = int((perf_counter() - step_started) * 1000)
        with connection() as conn:
            conn.execute(
                "update task_run set status=?,finished_at=?,duration_ms=?,message=?,error_type=? where task_run_id=?",
                (status, utc_now(), elapsed, message, error_type, task_id),
            )
        results.append(dict(task_id=child, status=status, message=message, source_rows=0, loaded_rows=0, rejected_rows=0))
    _finish_run(run_id, FULL_PIPELINE_ID, results, started)


def _reuse_stage(run_id, child, load_date, stage):
    """Resume: keep a completed stage instead of re-running it, after re-verifying its output now."""
    task_id = f"{run_id}__{child}"
    began = perf_counter()
    with connection() as conn:
        conn.execute("update task_run set status='RUNNING',phase='RESUME_CHECK',started_at=?,target_path=? where task_run_id=?",
                     (utc_now(), stage.get("child_run_id"), task_id))
    status, error_type = "SKIPPED", None
    message = f"Reused: {stage['reason']}."
    if child == RAW_DAG_ID:
        batch = verify_stg_batch(load_date)  # Execution-time re-check of all 18 files and checksums.
        if batch["complete"]:
            message = f"Reused: {stage['reason']}. STG batch verified at resume ({len(RAW_ENTITIES)}/{len(RAW_ENTITIES)} files, checksums match)."
        else:
            status, error_type = "FAILED", "StgBatchIncomplete"
            message = "STG batch is no longer verified and complete: " + "; ".join(batch["problems"][:5])
    elapsed = int((perf_counter() - began) * 1000)
    with connection() as conn:
        conn.execute("update task_run set status=?,phase='RESUME_CHECK',finished_at=?,duration_ms=?,message=?,error_type=? where task_run_id=?",
                     (status, utc_now(), elapsed, message, error_type, task_id))
    return dict(task_id=child, status=status, message=message, source_rows=0, loaded_rows=0, rejected_rows=0)


def _commit_postgres(run_id, context, results, started):
    """Prepared tasks turn into committed success only after a single DB commit."""
    failure = next((r["message"] for r in results if r["status"] not in {"SUCCESS", "SKIPPED"}), None)
    reports = None
    if failure is None:
        try:
            with task_step(results[-1]["task_run_id"], "COMMIT_POSTGRES_BATCH") as metadata:
                reports = context.commit(run_id)
                metadata.update(transaction_scope="selected_tables_atomic", tables=list(reports), reconciliation_status="PASSED",
                                processing_mode="FORCE_REPROCESS" if getattr(context, "force", False) else "INCREMENTAL")
        except Exception as exc:
            failure = str(exc)
    with connection() as conn:
        for result in results:
            if result["status"] not in {"SUCCESS", "SKIPPED"}:
                continue
            if failure:
                result.update(status="FAILED", loaded_rows=0, reconciliation_status="FAILED",
                              message="PostgreSQL batch was not committed: " + failure)
                conn.execute("UPDATE task_run SET status='FAILED',phase='ROLLBACK_POSTGRES',loaded_rows=0,message=?,error_type='PostgresBatchRollback' WHERE task_run_id=?", (result["message"], result["task_run_id"]))
            else:
                report = reports[result["task_id"]]
                loaded = report.get("daily_upserted_rows", report["actual_rows"])
                result.update(loaded_rows=loaded, reconciliation_status="PASSED", message=f"PostgreSQL atomic batch committed; {loaded} daily rows upserted, {report.get('daily_ignored_older_rows', 0)} older rows ignored; keys, rows and money verified")
                conn.execute("UPDATE task_run SET phase='COMMITTED_POSTGRES',loaded_rows=?,message=?,checksum=? WHERE task_run_id=?", (loaded, result["message"], report["verified_content_sha256"], result["task_run_id"]))
                parent = conn.execute("SELECT parent_run_id FROM pipeline_run WHERE run_id=?", (run_id,)).fetchone()
                if parent and parent[0]:
                    conn.execute("UPDATE task_run SET resolved_at=? WHERE run_id=? AND task_id=? AND status IN ('FAILED','BLOCKED') AND resolved_at IS NULL", (utc_now(), parent[0], result["task_id"]))
    _finish_run(run_id, "wph_stg_to_postgres", results, started)


def _backup_completed_warehouse(run_id, results, started):
    """Keep the DAG active until its Drive backup is verified or visibly failed."""
    from .warehouse_backup import backup_warehouse

    task_id = results[-1]["task_id"]
    task_run_id = f"{run_id}__{task_id}"
    with connection() as conn:
        conn.execute("update pipeline_run set status='RUNNING',finished_at=NULL where run_id=?", (run_id,))
    try:
        with task_step(task_run_id, "BACKUP_SQLITE_DRIVE") as metadata:
            result = backup_warehouse(run_id)
            metadata.update(result)
        with connection() as conn:
            stored = conn.execute("select metadata_json from pipeline_run where run_id=?", (run_id,)).fetchone()
            data = json.loads(stored[0])
            data["warehouse_backup"] = result
            conn.execute("update pipeline_run set metadata_json=? where run_id=?", (json.dumps(data), run_id))
    except Exception as exc:
        message = f"SQLite data committed locally, but Drive backup failed: {exc}. Retry this task to retry the backup."
        with connection() as conn:
            conn.execute("update task_run set status='FAILED',phase='BACKUP_SQLITE_DRIVE',message=?,error_type='BackupError',stack_trace=? where task_run_id=?",
                         (message, traceback.format_exc(limit=6), task_run_id))
        results[-1] = {**results[-1], "status": "FAILED", "message": message}
    _finish_run(run_id, "wph_stg_to_sqlite", results, started)


def _finish_run(run_id, dag_id, results, started, incomplete=()):
    failed = [result for result in results if result["status"] not in {"SUCCESS", "SKIPPED"}]
    primary_failure = next(
        (result for result in failed if result["status"] == "FAILED"), failed[0] if failed else None
    )
    counted = results
    if dag_id == SCORE_ID:
        # Do not add source tables, feature Pets and scored Pets across stages.
        counted = [r for r in results if r["task_id"] == "verify_and_publish"]
    source = sum(r["source_rows"] for r in counted)
    loaded = sum(r["loaded_rows"] for r in counted)
    rejected = sum(r["rejected_rows"] for r in counted)
    # RAW/STG preserve row grain. The analytical DAG may legitimately aggregate
    # or enrich rows (for example many timestamps become one dim_date row).
    recon = (
        ("PASSED" if not failed and all(r.get("reconciliation_status") == "PASSED" for r in results) else "FAILED")
        if dag_id in WAREHOUSE_DAGS
        else ("PASSED" if not failed and source == loaded + rejected else "FAILED")
    )
    if incomplete:
        recon = "FAILED"
    status = "FAILED" if failed or recon == "FAILED" else "SUCCESS"
    duration_ms = int((perf_counter() - started) * 1000)
    with connection() as conn:
        conn.execute(
            "update pipeline_run set status=?,finished_at=?,duration_ms=?,source_rows=?,loaded_rows=?,rejected_rows=?,reconciliation_status=?,error_message=? where run_id=?",
            (
                status,
                utc_now(),
                duration_ms,
                source,
                loaded,
                rejected,
                recon,
                primary_failure["message"] if primary_failure else ("Incomplete STG batch: " + "; ".join(incomplete) if incomplete else None),
                run_id,
            ),
        )


def _execute_task(run_id, dag_id, task_id, load_date, parent_run_id, dwh_context=None):
    task_run_id = f"{run_id}__{task_id}"
    start = perf_counter()
    with connection() as conn:
        conn.execute(
            "update task_run set status='RUNNING',phase=?,started_at=? where task_run_id=?",
            (_phase(dag_id), utc_now(), task_run_id),
        )
    try:
        stg_store = None if dag_id in (SCORE_ID, OPS_ID) else (dwh_context.stg if dwh_context else storage_backend("stg"))
        if dag_id == OPS_ID:
            from .tasks import crm_daily_ops
            with task_step(task_run_id, "REFRESH_ACTIONABLE_QUEUE") as counts:
                payload = crm_daily_ops.run(load_date, force=_run_mode(run_id) == FORCE)
                counts.update(payload)
            # Execution status (task/run) and publication status (active queue) are recorded separately.
            _merge_run_metadata(run_id, {"crm_publication": {key: payload.get(key) for key in (
                "publication_status", "publication", "active_queue_as_of_date", "active_snapshot", "snapshot_id", "history_path")}})
        elif dag_id == SCORE_ID:
            from .tasks import dwh_to_crm
            payload = dwh_to_crm.run(task_id, dwh_context, lambda phase: task_step(task_run_id, phase))
        else:
            mart_store = dwh_context.dwh if dwh_context else storage_backend("mart")
            payload = stg_to_dwh.run(
                task_id,
                load_date,
                stg_store,
                mart_store,
                step=lambda phase: task_step(task_run_id, phase),
                run_id=run_id,
                current_context=dwh_context,
            )
            if payload.get("reconciliation_status") != "PASSED":
                raise ValueError("DWH destination readback reconciliation has not passed")
        outcome = _payload_outcome(payload)
    except Exception as exc:
        outcome = _exception_outcome(exc)
    return _store_task_result(
        run_id, dag_id, task_id, parent_run_id, outcome, int((perf_counter() - start) * 1000)
    )


def _payload_outcome(payload):
    status = payload.get("status", "SUCCESS")
    return {
        "payload": payload,
        "status": status,
        "message": payload.get("message", "Completed and reconciled"),
        "error_type": "DataQualityError" if status == "FAILED" else None,
        "stack": None,
    }


def _exception_outcome(exc):
    return {
        "payload": {"source_rows": 0, "loaded_rows": 0, "rejected_rows": 0},
        "status": "FAILED",
        "message": str(exc),
        "error_type": type(exc).__name__,
        "stack": traceback.format_exc(limit=8),
    }


def _store_task_result(run_id, dag_id, task_id, parent_run_id, outcome, duration_ms):
    """Persist one task's terminal status, counts, checksum and execution time."""
    task_run_id = f"{run_id}__{task_id}"
    payload, status = outcome["payload"], outcome["status"]
    result = {
        "task_run_id": task_run_id,
        "task_id": task_id,
        "status": status,
        "message": outcome["message"],
        "duration_ms": duration_ms,
        "source_rows": int(payload.get("source_rows", 0)),
        "loaded_rows": int(payload.get("loaded_rows", 0)),
        "rejected_rows": int(payload.get("rejected_rows", 0)),
        "reconciliation_status": payload.get("reconciliation_status"),
        "checksum": payload.get("checksum"),
    }
    with connection() as conn:
        conn.execute(
            """update task_run set status=?,finished_at=?,duration_ms=?,source_rows=?,loaded_rows=?,rejected_rows=?,
               checksum=?,source_path=?,target_path=?,quarantine_path=?,message=?,error_type=?,stack_trace=? where task_run_id=?""",
            (
                status,
                utc_now(),
                duration_ms,
                result["source_rows"],
                result["loaded_rows"],
                result["rejected_rows"],
                payload.get("checksum"),
                payload.get("source_path"),
                payload.get("target_path"),
                payload.get("quarantine_path"),
                outcome["message"],
                outcome["error_type"],
                outcome["stack"],
                task_run_id,
            ),
        )
        if status in DONE and parent_run_id and dag_id != "wph_stg_to_postgres":
            conn.execute(
                "update task_run set resolved_at=? where run_id=? and task_id=? and status in ('FAILED','BLOCKED') and resolved_at is null",
                (utc_now(), parent_run_id, task_id),
            )
    return result


def _execute_raw_to_stg(run_id, load_date, tasks, parent_run_id, started, max_workers=None):
    """Process valid files independently; enforce completeness at the batch gate."""
    workers = min(RAW_TO_STG_MAX_WORKERS, max(1, int(max_workers or RAW_TO_STG_MAX_WORKERS)))
    raw_store, stg_store = storage_backend("raw"), storage_backend("stg")
    mode = _run_mode(run_id)
    with connection() as conn:
        conn.execute(
            "update task_run set status='RUNNING',phase='PREFLIGHT' where run_id=? and status='QUEUED'",
            (run_id,),
        )

    validate_started = perf_counter()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="raw-stg-validate") as pool:
        futures = {
            task_id: pool.submit(_validate_file, run_id, task_id, load_date, raw_store, stg_store, mode)
            for task_id in tasks
        }
        checked = {task_id: future.result() for task_id, future in futures.items()}
    validate_ms = int((perf_counter() - validate_started) * 1000)

    failed = [task_id for task_id in tasks if checked[task_id]["state"] not in {"READY", "UNCHANGED"}]
    results = {}
    write_started = perf_counter()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="raw-stg-write") as pool:
        futures = {}
        for task_id, check in checked.items():
            if check["state"] == "READY":
                futures[task_id] = pool.submit(_write_file, run_id, task_id, parent_run_id, stg_store, check)
            elif check["state"] == "PREFLIGHT_FAILED":
                results[task_id] = _preflight_failed_task(run_id, task_id, check["message"])
            else:
                results[task_id] = _store_task_result(
                    run_id, RAW_DAG_ID, task_id, parent_run_id, check["outcome"], check["elapsed_ms"])
        results.update({task_id: future.result() for task_id, future in futures.items()})
    write_ms = int((perf_counter() - write_started) * 1000)
    results = [results[task_id] for task_id in tasks]

    batch = verify_stg_batch(load_date, current_run_id=run_id)
    _merge_run_metadata(run_id, {
        "stg_batch": {
            "processing_mode": mode,
            "max_workers": workers,
            "validate_ms": validate_ms,
            "write_ms": write_ms,
            "validation_barrier": "PASSED" if not failed else "FAILED",
            "files": {
                r["task_id"]: {"status": r["status"], "checksum": r.get("checksum") or checked[r["task_id"]].get("checksum"),
                               "duration_ms": r["duration_ms"]}
                for r in results
            },
            "batch_complete": batch["complete"],
            "batch_problems": batch["problems"],
        }
    })
    _finish_run(run_id, RAW_DAG_ID, results, started, incomplete=batch["problems"])


def _validate_file(run_id, task_id, load_date, raw_store, stg_store, mode="INCREMENTAL"):
    """Read, checksum and fully validate one RAW file. Never raises; never writes."""
    task_run_id = f"{run_id}__{task_id}"
    with connection() as conn:
        conn.execute(
            "update task_run set phase=?,started_at=? where task_run_id=?",
            (_phase(RAW_DAG_ID), utc_now(), task_run_id),
        )
    try:
        metadata, issues = raw_to_stg.preflight(
            [task_id], load_date, raw_store, step=lambda _entity, phase: task_step(task_run_id, phase)
        )
    except Exception as exc:  # defensive: preflight already isolates per-file errors
        metadata, issues = {}, {task_id: str(exc)}
    if issues:
        return {"state": "PREFLIGHT_FAILED", "message": issues[task_id]}
    source = metadata[task_id]
    work_started = perf_counter()
    try:
        relative_path = f"load_date={load_date}/{task_id}.csv"
        with task_step(task_run_id, "CHECKSUM") as counts:
            previous = row_for_checksum(RAW_DAG_ID, task_id, load_date, source["checksum"])
            if previous:
                previous = previous if verified_content(stg_store, relative_path, previous["stg_checksum"], stg=True) else None
                if previous:
                    counts["stg_checksum"] = previous["stg_checksum"]
            counts["processing_mode"] = mode
            if mode == FORCE and previous:
                # Force Reprocess: ignore the verified-unchanged shortcut; validate and write this file again.
                counts["checksum_match_ignored"] = True
                previous = None
            counts["unchanged"] = bool(previous)
        if previous:
            state, outcome = "UNCHANGED", _payload_outcome({
                "source_rows": previous["source_rows"],
                "loaded_rows": previous["loaded_rows"],
                "rejected_rows": previous["rejected_rows"],
                "checksum": previous["checksum"],
                "source_path": previous["source_path"],
                "target_path": previous["target_path"],
                "quarantine_path": previous["quarantine_path"],
                "status": "SKIPPED",
                "message": "Checksum unchanged; previously processed output remains current",
            })
            prepared = None
        else:
            prepared = raw_to_stg.prepare(
                task_id,
                load_date,
                run_id,
                raw_store,
                source_text=source["text"],
                source_path=source["source_path"],
                step=lambda phase: task_step(task_run_id, phase),
            )
            state = "FAILED" if prepared["status"] == "FAILED" else "READY"
            outcome = _payload_outcome(prepared) if state == "FAILED" else None
    except Exception as exc:
        state, outcome, prepared = "FAILED", _exception_outcome(exc), None
    elapsed = source["preflight_duration_ms"] + int((perf_counter() - work_started) * 1000)
    return {"state": state, "outcome": outcome, "prepared": prepared,
            "checksum": source["checksum"], "elapsed_ms": elapsed}


def _write_file(run_id, task_id, parent_run_id, stg_store, check):
    """Write one validated file. Failures stay with this file and never cancel others."""
    task_run_id = f"{run_id}__{task_id}"
    started = perf_counter()
    try:
        outcome = _payload_outcome(
            raw_to_stg.write(check["prepared"], stg_store, step=lambda phase: task_step(task_run_id, phase))
        )
    except Exception as exc:
        outcome = _exception_outcome(exc)
        outcome["payload"] = {**outcome["payload"], "checksum": check["checksum"]}
    elapsed = check["elapsed_ms"] + int((perf_counter() - started) * 1000)
    return _store_task_result(run_id, RAW_DAG_ID, task_id, parent_run_id, outcome, elapsed)


STG_HASH_SQL = """(select json_extract(e.metadata_json,'$.stg_checksum')
    from task_event e where e.task_run_id=t.task_run_id and e.status='SUCCESS'
    and e.phase in ('CHECKSUM','VERIFY_STG') order by e.event_id desc limit 1)"""


def verified_content(store, path, expected, *, stg=False):
    if not expected:
        return False
    try:
        actual = raw_to_stg.with_io_retry(lambda: store.read_text(path))
    except Exception:
        return False
    return (raw_to_stg.stg_checksum(actual) if stg else hashlib.sha256(actual.encode("utf-8")).hexdigest()) == expected


def _latest_raw_task_runs(conn, load_date):
    latest = {}
    for record in conn.execute(
        f"""select t.task_id,t.status,t.checksum,t.duration_ms,t.rejected_rows,t.target_path,t.run_id,t.finished_at,
           {STG_HASH_SQL} as stg_checksum
           from task_run t join pipeline_run r on r.run_id=t.run_id
           where r.dag_id=? and r.load_date=? and t.status not in ('QUEUED','RUNNING')
           order by t.finished_at""",
        (RAW_DAG_ID, load_date),
    ).fetchall():
        latest[record["task_id"]] = dict(record)
    return latest


def _audit_batch(load_date, current_run_id=None):
    """Audit-log part of the STG batch check (no storage reads): active RAW run and latest attempt per file."""
    with connection() as conn:
        active = conn.execute(
            """select run_id from pipeline_run where dag_id=? and load_date=?
               and status in ('QUEUED','RUNNING') and run_id is not ? limit 1""",
            (RAW_DAG_ID, load_date, current_run_id),
        ).fetchone()
        latest = _latest_raw_task_runs(conn, load_date)
    problems = [f"RAW → STG run {active['run_id']} is still in progress"] if active else []
    for entity in RAW_ENTITIES:
        record = latest.get(entity)
        if not record:
            problems.append(f"{entity}: not loaded")
        elif record["status"] not in DONE or record["rejected_rows"] or not record["checksum"] or not record["target_path"]:
            problems.append(f"{entity}: {record['status']}")
    return active, latest, problems


def verify_stg_batch(load_date, current_run_id=None):
    """A date's STG batch is complete only when all 18 files' latest attempts are verified."""
    return _verify_stg_batch(load_date, current_run_id)[0]


def _read_zone(store, load_date, names):
    """Current content of the named files (None = missing/unreadable). A listing failure verifies nothing."""
    try:
        return store.read_partition_texts(load_date, names, max_workers=RAW_TO_STG_MAX_WORKERS,
                                          retry=raw_to_stg.with_io_retry)
    except Exception:
        return {name: {"text": None, "uri": None} for name in names}


def _verify_stg_batch(load_date, current_run_id=None):
    """Full checksum verification of every candidate STG and RAW file (content downloaded, never metadata-only).

    Returns (result, verified): `verified` maps entity -> {text, checksum, uri} for STG files whose downloaded
    bytes matched the recorded STG checksum in THIS check. It is kept in memory only (never stored in metadata),
    and is meaningful only when result["complete"] is True.
    """
    active, latest, problems = _audit_batch(load_date, current_run_id)
    candidates = [entity for entity in RAW_ENTITIES if entity in latest
                  and latest[entity]["status"] in DONE and latest[entity]["checksum"]
                  and latest[entity]["target_path"] and not latest[entity]["rejected_rows"]]
    verified = {}
    if candidates and not active:
        names = [f"{entity}.csv" for entity in candidates]
        stg_texts = _read_zone(storage_backend("stg"), load_date, names)
        raw_texts = _read_zone(storage_backend("raw"), load_date, names)
        for entity in candidates:
            stg, raw = stg_texts[f"{entity}.csv"], raw_texts[f"{entity}.csv"]
            expected_stg = latest[entity]["stg_checksum"]
            if not expected_stg or stg["text"] is None or raw_to_stg.stg_checksum(stg["text"]) != expected_stg:
                problems.append(f"{entity}: STG missing, changed or not verified; rerun file")
            elif raw["text"] is None or hashlib.sha256(raw["text"].encode("utf-8")).hexdigest() != latest[entity]["checksum"]:
                problems.append(f"{entity}: RAW missing or changed; rerun file")
            else:
                verified[entity] = {"text": stg["text"], "checksum": expected_stg, "uri": stg["uri"]}
    result = {
        "load_date": load_date,
        "complete": not problems,
        "problems": problems,
        "files": {
            entity: {key: latest[entity][key] for key in ("status", "checksum", "duration_ms", "run_id")}
            for entity in RAW_ENTITIES
            if entity in latest
        },
    }
    return result, (verified if result["complete"] else {})


def _merge_run_metadata(run_id, values):
    with connection() as conn:
        stored = conn.execute("select metadata_json from pipeline_run where run_id=?", (run_id,)).fetchone()
        data = json.loads((stored[0] if stored else None) or "{}")
        data.update(values)
        conn.execute("update pipeline_run set metadata_json=? where run_id=?", (json.dumps(data), run_id))


def row_for_checksum(dag_id, task_id, load_date, checksum):
    with connection() as conn:
        return conn.execute(
            f"""select t.*, {STG_HASH_SQL} AS stg_checksum from task_run t join pipeline_run r on r.run_id=t.run_id
               where r.dag_id=? and r.load_date=? and t.task_id=? and t.checksum=?
               and t.status in ('SUCCESS','SKIPPED') and t.rejected_rows=0
               order by t.finished_at desc limit 1""",
            (dag_id, load_date, task_id, checksum),
        ).fetchone()


def _preflight_failed_task(run_id, task_id, message):
    task_run_id = f"{run_id}__{task_id}"
    now = utc_now()
    timing = rows(
        "select min(occurred_at) started_at,sum(duration_ms) duration_ms from task_event where task_run_id=?",
        (task_run_id,),
    )[0]
    with connection() as conn:
        conn.execute(
            """update task_run set status='FAILED',phase='PREFLIGHT',started_at=?,finished_at=?,duration_ms=?,
               message=?,error_type='PreflightError' where task_run_id=?""",
            (timing["started_at"] or now, now, timing["duration_ms"], message, task_run_id),
        )
    return {
        "task_run_id": task_run_id,
        "task_id": task_id,
        "status": "FAILED",
        "message": message,
        "duration_ms": timing["duration_ms"],
        "source_rows": 0,
        "loaded_rows": 0,
        "rejected_rows": 0,
    }


def _blocked_task(run_id, task_id, dependencies, message=None):
    task_run_id = f"{run_id}__{task_id}"
    message = message or "Blocked by incomplete dependencies: " + ", ".join(dependencies)
    with connection() as conn:
        conn.execute(
            """update task_run set status='BLOCKED',phase='DEPENDENCY',started_at=?,finished_at=?,
               message=?,error_type='DependencyError' where task_run_id=?""",
            (utc_now(), utc_now(), message, task_run_id),
        )
    return {
        "task_run_id": task_run_id,
        "task_id": task_id,
        "status": "BLOCKED",
        "message": message,
        "duration_ms": None,
        "source_rows": 0,
        "loaded_rows": 0,
        "rejected_rows": 0,
    }


def _phase(dag_id):
    return {"wph_raw_to_stg": "VALIDATE_LOAD", "wph_stg_to_sqlite": "TRANSFORM_LOAD", "wph_stg_to_postgres": "PREPARE_POSTGRES", SCORE_ID: "CRM_SCORING", OPS_ID: "CRM_DAILY_OPS"}[dag_id]


def _next_attempt(conn, parent_run_id, task_id):
    if not parent_run_id:
        return 1
    parent = conn.execute(
        "select attempt from task_run where run_id=? and task_id=? order by started_at desc limit 1",
        (parent_run_id, task_id),
    ).fetchone()
    return int(parent["attempt"] or 1) + 1 if parent else 1
