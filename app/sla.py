"""Manual SLA checks for one load date (T-1 processing, local time in settings.timezone).

Evidence, never invention:
- Source arrival comes from storage metadata (Drive createdTime / local file creation time).
- DWH and CRM completion come from the audit trail: committed, reconciled runs only.
- When no arrival/completion time exists, only *observations* made by these manual checks are used
  (first time seen complete, last time seen incomplete). An observation is never reported as arrival time.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import settings
from .db import connection, utc_now
from .pipeline.registry import MART_TASKS, OPS_ID, RAW_ENTITIES

ON_TIME, PENDING, BREACHED, LATE, UNKNOWN = "ON TIME", "PENDING", "BREACHED", "LATE", "UNKNOWN"
SLAS = (
    ("source_delivery", "Source Delivery", "sla_source_delivery_time", f"All {len(RAW_ENTITIES)} required RAW files available"),
    ("data_availability", "Data Availability", "sla_data_availability_time", "DWH loaded and reconciled (all 9 tables)"),
    ("crm_availability", "CRM Availability", "sla_crm_availability_time", "Verified CRM Daily Ops queue published"),
)
DWH_DAG = "wph_stg_to_postgres"

OBSERVATION_DDL = """create table if not exists sla_observation (
  load_date text not null, subject text not null, first_complete_at text, last_incomplete_at text,
  primary key(load_date, subject))"""


def local_zone():
    return ZoneInfo(settings.timezone)


def parse_time(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def iso(value):
    return value.astimezone(local_zone()).isoformat() if value else None


def default_load_date(now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(local_zone())
    return (now.date() - timedelta(days=settings.sla_delivery_offset_days)).isoformat()


def targets(load_date: str) -> dict[str, datetime]:
    delivery = date.fromisoformat(load_date) + timedelta(days=settings.sla_delivery_offset_days)
    return {key: datetime.combine(delivery, time.fromisoformat(getattr(settings, attr)), tzinfo=local_zone())
            for key, _, attr, _ in SLAS}


def judge(target, now, *, completed_at=None, complete=False, first_seen=None, last_incomplete=None):
    """Status from evidence. `completed_at` is an actual time; first_seen/last_incomplete are observations."""
    if completed_at is not None:
        delay = (completed_at - target).total_seconds()
        return {"status": LATE if delay > 0 else ON_TIME, "completed_at": completed_at, "exact": True,
                "delay_seconds": max(0, delay), "delay_is_minimum": False}
    if complete:
        if first_seen is not None and first_seen <= target:
            return {"status": ON_TIME, "completed_at": None, "observed_by": first_seen, "exact": False,
                    "delay_seconds": 0, "delay_is_minimum": False}
        # Seen incomplete after the deadline, then complete: the breach is preserved after recovery.
        if last_incomplete is not None and last_incomplete > target and (first_seen is None or last_incomplete < first_seen):
            return {"status": LATE, "completed_at": None, "observed_after": last_incomplete, "observed_by": first_seen,
                    "exact": False, "delay_seconds": (last_incomplete - target).total_seconds(), "delay_is_minimum": True}
        return {"status": UNKNOWN, "completed_at": None, "observed_by": first_seen, "exact": False,
                "delay_seconds": None, "delay_is_minimum": False}
    if now <= target:
        return {"status": PENDING, "completed_at": None, "exact": False, "delay_seconds": None, "delay_is_minimum": False}
    return {"status": BREACHED, "completed_at": None, "exact": False,
            "delay_seconds": (now - target).total_seconds(), "delay_is_minimum": True}


def _observations(conn, load_date):
    conn.execute(OBSERVATION_DDL)
    rows = conn.execute("select subject,first_complete_at,last_incomplete_at from sla_observation where load_date=?", (load_date,))
    return {r["subject"]: (parse_time(r["first_complete_at"]), parse_time(r["last_incomplete_at"])) for r in rows}


def _observe(conn, load_date, subject, complete, now):
    stamp = now.astimezone(timezone.utc).isoformat()
    conn.execute("insert or ignore into sla_observation(load_date,subject) values(?,?)", (load_date, subject))
    if complete:
        conn.execute("update sla_observation set first_complete_at=coalesce(first_complete_at,?) where load_date=? and subject=?",
                     (stamp, load_date, subject))
    else:
        conn.execute("update sla_observation set last_incomplete_at=? where load_date=? and subject=?", (stamp, load_date, subject))


def _source_files(raw_store, load_date):
    try:
        return raw_store.partition_files(load_date), None
    except Exception as exc:  # storage unreachable: availability is unknown, not "missing"
        return None, f"{type(exc).__name__}: {exc}"[:200]


def _validation_status(conn, load_date):
    latest = {}
    for record in conn.execute(
        """select t.task_id,t.status from task_run t join pipeline_run r on r.run_id=t.run_id
           where r.dag_id='wph_raw_to_stg' and r.load_date=? and t.status not in ('QUEUED','RUNNING') order by t.finished_at""",
        (load_date,),
    ):
        latest[record["task_id"]] = record["status"]
    return latest


def _first_pipeline_reads(conn, load_date):
    """Earliest successful RAW read per file (audit trail): proof the file existed by then."""
    return {r[0]: parse_time(r[1]) for r in conn.execute(
        """select t.task_id, min(e.occurred_at) from task_event e join task_run t on t.task_run_id=e.task_run_id
           join pipeline_run r on r.run_id=t.run_id where r.dag_id='wph_raw_to_stg' and r.load_date=?
           and e.phase='READ_SOURCE' and e.status='SUCCESS' group by t.task_id""", (load_date,))}


def _source_delivery(conn, load_date, target, now, raw_store, record):
    files, error = _source_files(raw_store, load_date)
    validation = _validation_status(conn, load_date)
    first_reads = _first_pipeline_reads(conn, load_date)
    if record and files is not None:
        for entity in RAW_ENTITIES:
            meta = files.get(f"{entity}.csv")
            _observe(conn, load_date, "raw:" + entity, bool(meta and meta["usable"]), now)
    seen = _observations(conn, load_date)
    rows = []
    for entity in RAW_ENTITIES:
        name, meta = f"{entity}.csv", (files or {}).get(f"{entity}.csv")
        present = bool(meta and meta["usable"])
        first_seen, last_missing = seen.get("raw:" + entity, (None, None))
        created, first_read = parse_time((meta or {}).get("arrival_at")), first_reads.get(entity)
        # A storage object created after the pipeline already read this file is a replacement: its creation time
        # is not the original delivery time. Then only "available by first pipeline read" is known.
        replaced = bool(present and created and first_read and created > first_read)
        arrival = created if present and not replaced else None
        bound = min((t for t in (first_seen, first_read) if t), default=None)
        verdict = (judge(target, now, completed_at=arrival, complete=present, first_seen=bound, last_incomplete=last_missing)
                   if files is not None else {"status": UNKNOWN, "completed_at": None, "exact": False, "delay_seconds": None})
        rows.append({"entity": entity, "file": name, "present": present, "status": verdict["status"],
                     "arrival_at": iso(arrival), "arrival_basis": (meta or {}).get("arrival_basis") if arrival else None,
                     "replaced_at": iso(created) if replaced else None, "first_read_at": iso(first_read),
                     "modified_at": iso(parse_time((meta or {}).get("modified_at"))),
                     "size": (meta or {}).get("size"), "first_seen_at": iso(first_seen), "last_missing_at": iso(last_missing),
                     "ambiguous": bool((meta or {}).get("ambiguous")), "validation": validation.get(entity, "NOT RUN"),
                     "delay_seconds": verdict.get("delay_seconds"), "delay_is_minimum": verdict.get("delay_is_minimum", False)})
    present = sum(r["present"] for r in rows)
    if files is None:
        summary = {"status": UNKNOWN, "completed_at": None, "exact": False, "delay_seconds": None, "delay_is_minimum": False}
        detail = "Storage metadata unavailable: " + error
    elif present < len(RAW_ENTITIES):
        summary = judge(target, now, complete=False)
        missing = [r["file"] for r in rows if not r["present"]]
        detail = f"{present}/{len(RAW_ENTITIES)} files available · missing: " + ", ".join(missing[:4]) + (f" +{len(missing) - 4} more" if len(missing) > 4 else "")
    else:
        statuses = {r["status"] for r in rows}
        arrivals = [parse_time(r["arrival_at"]) for r in rows]
        exact = all(arrivals)
        completed = max(arrivals) if exact else None
        status = LATE if LATE in statuses else UNKNOWN if UNKNOWN in statuses else ON_TIME
        delays = [r["delay_seconds"] for r in rows if r["status"] == LATE and r["delay_seconds"] is not None]
        summary = {"status": status, "completed_at": completed, "exact": exact,
                   "observed_by": None if exact else max((t for t in (min((x for x in (parse_time(r["first_seen_at"]), parse_time(r["first_read_at"])) if x), default=None)
                                                                   for r in rows) if t), default=None),
                   "delay_seconds": (max(0, (completed - target).total_seconds()) if exact else max(delays) if delays else None),
                   "delay_is_minimum": not exact and bool(delays)}
        detail = f"{present}/{len(RAW_ENTITIES)} files available"
        if not exact:
            replaced = sum(bool(r["replaced_at"]) for r in rows)
            detail += f" · {replaced} replaced after first delivery" if replaced else " · arrival time not recorded for some files"
    return summary, detail, rows, error


def _dwh_availability(conn, load_date, target, now, record, warehouse_reports):
    committed = dict(conn.execute(
        f"""select t.task_id, min(r.finished_at) from task_run t join pipeline_run r on r.run_id=t.run_id
            where r.dag_id=? and r.load_date=? and r.status='SUCCESS' and r.reconciliation_status='PASSED' and t.status='SUCCESS'
            and t.task_id in ({','.join('?' * len(MART_TASKS))}) group by t.task_id""", (DWH_DAG, load_date, *MART_TASKS)).fetchall())
    latest = conn.execute("select status,reconciliation_status,error_message,finished_at from pipeline_run where dag_id=? and load_date=? "
                          "order by started_at desc limit 1", (DWH_DAG, load_date)).fetchone()
    complete_record = len(committed) == len(MART_TASKS)
    completed_at = max(parse_time(v) for v in committed.values()) if complete_record else None
    basis = "Committed and reconciled PostgreSQL runs" if complete_record else None
    complete = complete_record
    if not complete_record:  # loaded outside this audit trail? Only the verified warehouse reports may say so.
        try:
            reports = warehouse_reports() if warehouse_reports else None
        except Exception:
            reports = None
        if reports and all(load_date in (reports.get(t) or {}).get("source_dates", []) and
                           (reports.get(t) or {}).get("reconciliation_status") == "PASSED" for t in MART_TASKS):
            complete, basis = True, "Verified warehouse reports (completion time not recorded)"
    if record:
        _observe(conn, load_date, "sla:data_availability", complete, now)
    first_seen, last_incomplete = _observations(conn, load_date).get("sla:data_availability", (None, None))
    verdict = judge(target, now, completed_at=completed_at, complete=complete, first_seen=first_seen, last_incomplete=last_incomplete)
    detail = f"{len(committed)}/{len(MART_TASKS)} tables committed and reconciled"
    if latest and latest["status"] != "SUCCESS":
        detail += f" · latest attempt {latest['status']}" + (f" ({latest['reconciliation_status']})" if latest["reconciliation_status"] else "")
    return verdict, detail, basis


def _crm_availability(conn, load_date, target, now, record, queue_reader):
    first = conn.execute("select min(finished_at) from pipeline_run where dag_id=? and load_date=? and status='SUCCESS' "
                         "and reconciliation_status='PASSED'", (OPS_ID, load_date)).fetchone()[0]
    latest = conn.execute("select status,error_message from pipeline_run where dag_id=? and load_date=? order by started_at desc limit 1",
                          (OPS_ID, load_date)).fetchone()
    completed_at, complete, basis, published_by = parse_time(first), bool(first), "Verified CRM Daily Ops run" if first else None, None
    if not first:
        queue = queue_reader() if queue_reader else None
        if queue and queue.get("queue_as_of_date") == load_date:
            # The published queue proves availability; its update time is an upper bound, not the publish time.
            complete, basis, published_by = True, "Published CRM queue (publish time not recorded)", parse_time(queue.get("queue_updated_at"))
    if record:
        _observe(conn, load_date, "sla:crm_availability", complete, now)
    first_seen, last_incomplete = _observations(conn, load_date).get("sla:crm_availability", (None, None))
    if published_by and (first_seen is None or published_by < first_seen):
        first_seen = published_by
    verdict = judge(target, now, completed_at=completed_at, complete=complete, first_seen=first_seen, last_incomplete=last_incomplete)
    detail = "Queue published" if complete else "No verified queue for this load date"
    if latest and latest["status"] != "SUCCESS":
        detail += f" · latest attempt {latest['status']}"
    return verdict, detail, basis


def _attribution(upstream, downstream, window_seconds, upstream_label, pipeline_label):
    """Separate upstream lateness from this stage's own processing time."""
    status = downstream["status"]
    if status not in (LATE, BREACHED):
        return None, None
    up_late = upstream["status"] in (LATE, BREACHED, PENDING)
    processing = None
    if upstream.get("exact") and downstream.get("exact"):
        processing = (downstream["completed_at"] - upstream["completed_at"]).total_seconds()
        if processing < 0:  # inconsistent evidence: never report a negative processing time
            processing = None
    if status == BREACHED:  # still not done: waiting on upstream, or upstream was ready and this stage is behind
        return (upstream_label if up_late else pipeline_label), processing
    over = processing is not None and processing > window_seconds
    if up_late and over:
        return f"{upstream_label} + {pipeline_label.lower()}", processing
    if up_late:
        return upstream_label, processing
    return pipeline_label, processing


def evaluate(load_date: str, *, now=None, record=False, raw_store=None, warehouse_reports=None, queue_reader=None) -> dict:
    """Evaluate the three SLAs. `record=True` (manual check) persists observations; reading never invents times."""
    date.fromisoformat(load_date)
    now = now or datetime.now(timezone.utc)
    if raw_store is None:
        from .storage import storage_backend
        raw_store = storage_backend("raw")
    due = targets(load_date)
    with connection() as conn:
        source, source_detail, files, storage_error = _source_delivery(conn, load_date, due["source_delivery"], now, raw_store, record)
        dwh, dwh_detail, dwh_basis = _dwh_availability(conn, load_date, due["data_availability"], now, record, warehouse_reports)
        crm, crm_detail, crm_basis = _crm_availability(conn, load_date, due["crm_availability"], now, record, queue_reader)
    window_dwh = (due["data_availability"] - due["source_delivery"]).total_seconds()
    window_crm = (due["crm_availability"] - due["data_availability"]).total_seconds()
    dwh_cause, dwh_processing = _attribution(source, dwh, window_dwh, "Source delay", "Pipeline delay")
    crm_cause, crm_processing = _attribution(dwh, crm, window_crm, "Upstream DWH delay", "CRM processing delay")
    source_basis = files[0]["arrival_basis"] if files and all(f["arrival_basis"] for f in files) else (
        "Storage metadata + RAW → STG read audit + SLA check observations" if files else None)

    def card(key, verdict, detail, basis, cause=None, processing=None, window=None):
        name, description = next((n, d) for k, n, _, d in SLAS if k == key)
        return {"key": key, "name": name, "description": description, "target": iso(due[key]), "status": verdict["status"],
                "completed_at": iso(verdict.get("completed_at")), "observed_by": iso(verdict.get("observed_by")),
                "observed_after": iso(verdict.get("observed_after")), "exact": verdict.get("exact", False),
                "basis": basis if verdict["status"] != PENDING and verdict["status"] != BREACHED else None,
                "delay_seconds": verdict.get("delay_seconds"), "delay_is_minimum": verdict.get("delay_is_minimum", False),
                "detail": detail, "cause": cause, "processing_seconds": processing, "processing_window_seconds": window}

    return {
        "load_date": load_date, "delivery_date": (date.fromisoformat(load_date) + timedelta(days=settings.sla_delivery_offset_days)).isoformat(),
        "timezone": settings.timezone, "checked_at": iso(now), "recorded": record,
        "config": {key: getattr(settings, attr) for key, _, attr, _ in SLAS} | {"delivery_offset_days": settings.sla_delivery_offset_days},
        "slas": [card("source_delivery", source, source_detail, source_basis),
                 card("data_availability", dwh, dwh_detail, dwh_basis, dwh_cause, dwh_processing, window_dwh),
                 card("crm_availability", crm, crm_detail, crm_basis, crm_cause, crm_processing, window_crm)],
        "sources": {"required": len(RAW_ENTITIES), "present": sum(f["present"] for f in files), "files": files,
                    "storage": type(raw_store).__name__, "storage_error": storage_error},
    }


def warehouse_reports():
    """Verified per-table load reports from PostgreSQL (fallback evidence only)."""
    from .pipeline.postgres_dwh import PostgresWarehouse, connect
    with connect(readonly=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '5s'")
        return PostgresWarehouse().reports(conn)


def published_queue():
    from .pipeline.tasks.dwh_to_crm import crm_root
    path = crm_root() / "queue.json"
    return json.loads(path.read_text()) if path.is_file() else None
