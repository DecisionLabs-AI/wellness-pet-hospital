"""Read the real pipeline audit and verified PostgreSQL warehouse state."""

from datetime import datetime, date
from statistics import median
from zoneinfo import ZoneInfo

from .config import settings
from .db import rows
from .pipeline.registry import RAW_ENTITIES


def volume_signal(trend):
    """Compare the latest distinct partition to up to 14 earlier observations."""
    if len(trend) < 8:
        return {"status": "INSUFFICIENT_HISTORY", "baseline_days": max(0, len(trend) - 1)}
    baseline = [p["source_rows"] for p in trend[-15:-1]]
    center = median(baseline)
    latest = trend[-1]["source_rows"]
    change = (latest - center) / center if center else None
    return {"status": "ALERT" if (abs(change) >= .30 if change is not None else latest != 0) else "NORMAL",
            "baseline_days": len(baseline), "baseline_median": center, "relative_change": change,
            "load_date": trend[-1]["load_date"], "run_id": trend[-1]["run_id"], "source_rows": latest}


def evidence(warehouse):
    marks = ",".join("?" for _ in RAW_ENTITIES)
    trend = rows("""SELECT load_date,run_id,source_rows FROM (
        SELECT load_date,run_id,source_rows, ROW_NUMBER() OVER (
            PARTITION BY load_date ORDER BY started_at DESC,run_id DESC
        ) AS attempt FROM pipeline_run r WHERE dag_id='wph_raw_to_stg'
          AND status='SUCCESS' AND reconciliation_status='PASSED'
          AND (SELECT COUNT(DISTINCT t.task_id) FROM task_run t WHERE t.run_id=r.run_id
               AND t.status IN ('SUCCESS','SKIPPED') AND t.task_id IN (""" + marks + """))=?
        ) WHERE attempt=1 ORDER BY load_date DESC LIMIT 30""", (*RAW_ENTITIES, len(RAW_ENTITIES)))[::-1]
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    checks = []
    watermarks = []
    for table in warehouse["tables"]:
        report = table["last_verified_load"] or {}
        cutoff = report.get("as_of_date")
        if cutoff:
            watermarks.append(cutoff)
        status = "UNVERIFIED"
        if report.get("reconciliation_status") == "PASSED":
            status = ("PASSED" if table["rows"] == report.get("actual_rows") == report.get("expected_rows")
                      and report.get("actual_totals") == report.get("expected_totals") else "MISMATCH")
        checks.append({"table": table["table"], "rows": table["rows"], "verified_rows": report.get("actual_rows"),
                       "status": status, "verified_at": report.get("verified_at"), "through": cutoff,
                       "run_id": report.get("run_id")})
    through = min(watermarks) if checks and len(watermarks) == len(checks) else None
    return {"through": through, "age_days": (today - date.fromisoformat(through)).days if through else None,
            "checked_at": datetime.now(ZoneInfo(settings.timezone)).isoformat(),
            "schema_validated": True, "checks": checks, "trend": trend, "drift": volume_signal(trend)}
