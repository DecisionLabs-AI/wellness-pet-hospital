"""Fixed read-only KPI queries; aggregate visits and billing at their own grains."""
from fastapi import HTTPException

from .config import settings
from .pipeline.postgres_dwh import PostgresWarehouse, PostgresWarehouseError, connect
from .pipeline.registry import MART_TASKS


def verified_coverage(reports):
    """Latest date covered by a verified DWH load: every warehouse table must have a PASSED report; the
    coverage is the earliest of their verified cutoffs. Returns None when any table is unverified."""
    cutoffs = []
    for table in MART_TASKS:
        report = reports.get(table) or {}
        if report.get("reconciliation_status") != "PASSED" or not report.get("as_of_date"):
            return None
        cutoffs.append(report["as_of_date"])
    return min(cutoffs) if cutoffs else None


def metrics(branch_id: int | None = None, *, all_branches: bool = False):
    warehouse = PostgresWarehouse()
    t = warehouse.table
    visits, lines, dates, branches = map(t, ("fct_visits", "fct_invoice_lines", "dim_date", "dim_branch"))
    try:
        with connect(readonly=True) as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            choices = conn.execute(f"SELECT branch_id, branch_name FROM {branches} ORDER BY branch_name, branch_id").fetchall()
            selected = next((b for b in choices if b["branch_id"] == branch_id), None)
            if branch_id is not None and selected is None:
                raise HTTPException(404, "Branch not found.")
            if branch_id is None and not all_branches:
                selected = next((b for b in choices if b["branch_name"] == settings.crm_branch_name), None)
                if selected is None:
                    selected = next((b for b in choices if "สุขุมวิท" in b["branch_name"] or "sukhumvit" in b["branch_name"].casefold()), None)
            params = {"branch": selected["branch_id"] if selected else None}
            def scoped(alias):
                return f"(%(branch)s::bigint IS NULL OR {alias}.branch_key = %(branch)s::bigint)"
            totals = conn.execute(f"""SELECT
                (SELECT COUNT(*) FROM {visits} f WHERE {scoped('f')}) AS visits,
                (SELECT COALESCE(SUM(net_amount_cents),0) FROM {lines} f WHERE {scoped('f')}) AS revenue_cents,
                (SELECT MAX(d.full_date) FROM {visits} v JOIN {dates} d ON v.visit_date_key=d.date_key WHERE {scoped('v')}) AS through""", params).fetchone()
            def performance(bucket, join, visit_key, invoice_key):
                return conn.execute(f"""WITH v AS (
                    SELECT {bucket} AS bucket, COUNT(*) AS visits FROM {visits} f
                    JOIN {join} ON {visit_key} WHERE {scoped('f')} GROUP BY 1
                ), r AS (
                    SELECT {bucket} AS bucket, SUM(f.net_amount_cents) AS revenue_cents FROM {lines} f
                    JOIN {join} ON {invoice_key} WHERE {scoped('f')} GROUP BY 1
                ) SELECT bucket, COALESCE(visits,0) AS visits,
                    COALESCE(revenue_cents,0) AS revenue_cents FROM v FULL JOIN r USING(bucket) ORDER BY bucket""", params).fetchall()
            branch = performance("d.branch_name", f"{branches} d", "d.branch_id=f.branch_key", "d.branch_id=f.branch_key")
            trend = performance("to_char(d.full_date,'YYYY-MM')", f"{dates} d", "d.date_key=f.visit_date_key", "d.date_key=f.invoice_date_key")
            retention = conn.execute(f"""WITH completed AS (
                SELECT DISTINCT v.pet_key, d.full_date AS day FROM {visits} v JOIN {dates} d
                ON v.visit_date_key=d.date_key WHERE v.visit_status='COMPLETED' AND {scoped('v')}
            ), first_two AS (
                SELECT pet_key, day, LEAD(day) OVER(PARTITION BY pet_key ORDER BY day) AS return_day,
                    ROW_NUMBER() OVER(PARTITION BY pet_key ORDER BY day) AS which FROM completed
            ) SELECT COUNT(*) AS eligible, COUNT(*) FILTER (WHERE return_day <= day+365) AS returned
            FROM first_two WHERE which=1 AND day+365 <= %(through)s::date""", {**params, "through": totals["through"]}).fetchone()
            data_as_of = verified_coverage(warehouse.reports(conn))
            return {"data_as_of": data_as_of, "totals": totals, "branches": branch, "trend": trend, "retention": retention,
                    "branch_options": choices, "selected_branch": selected}
    except PostgresWarehouseError:
        raise HTTPException(503, "PostgreSQL metrics are unavailable.") from None
