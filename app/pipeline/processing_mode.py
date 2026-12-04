"""RAW → STG processing mode with a DAG scope (single source of truth in platform_setting).

Stored: the selected mode (INCREMENTAL | FORCE_REPROCESS) and the DAGs it applies to ("Apply to DAGs").
Effective mode per DAG: FORCE_REPROCESS only if that mode is selected AND the DAG is checked; otherwise INCREMENTAL.

What FORCE_REPROCESS turns off (only these "nothing changed, skip it" shortcuts; every check stays):
- wph_raw_to_stg: reuse of a file whose RAW checksum matches a verified load and whose STG still verifies (SKIPPED).
  Forced: every selected file is fully validated and written again.
- wph_stg_to_postgres: skipping rows identical to the stored row. Forced: every row of the load date is re-upserted
  by key in the same single atomic transaction; older loads still never overwrite newer data, key collisions still
  fail, and row/money reconciliation still runs. Re-running is idempotent (same content, new loaded_at).
- wph_crm_daily_ops: not rewriting an identical queue (SKIPPED). Forced: the queue is recomputed from the verified
  warehouse and the existing scoring snapshot and republished atomically; window/newer-queue checks unchanged.
- wph_full_pipeline: its children (RAW → STG, STG → PostgreSQL, CRM Daily Ops) inherit the parent's captured mode.
The effective mode is captured into each run's metadata when it is queued, so a change only affects subsequent runs.
"""

import json

from ..db import connection, utc_now

INCREMENTAL, FORCE = "INCREMENTAL", "FORCE_REPROCESS"
MODES = {
    INCREMENTAL: "Incremental Processing — skip verified, unchanged files",
    FORCE: "Force Reprocess — revalidate and process all source files, regardless of checksum",
}
KEY, SCOPE_KEY = "processing_mode", "processing_mode_dags"
# The four operational DAGs. wph_pet_model_score is deliberately excluded (never re-scored by this setting).
AFFECTED_DAGS = ("wph_full_pipeline", "wph_raw_to_stg", "wph_stg_to_postgres", "wph_crm_daily_ops")


def effective_mode(setting, dag_id):
    return FORCE if setting["processing_mode"] == FORCE and dag_id in setting["apply_to_dags"] else INCREMENTAL


def get_processing_mode(conn=None):
    def read(c):
        rows = {r["key"]: r for r in c.execute(
            "select key,value,updated_at,updated_by from platform_setting where key in (?,?)", (KEY, SCOPE_KEY))}
        found = rows.get(KEY)
        mode = found["value"] if found and found["value"] in MODES else INCREMENTAL
        try:
            scope = [d for d in json.loads(rows[SCOPE_KEY]["value"]) if d in AFFECTED_DAGS] if SCOPE_KEY in rows else list(AFFECTED_DAGS)
        except ValueError:
            scope = list(AFFECTED_DAGS)
        setting = {"processing_mode": mode, "apply_to_dags": scope, "label": MODES[mode],
                   "updated_at": found["updated_at"] if found else None, "updated_by": found["updated_by"] if found else None,
                   "default": found is None, "affected_dags": list(AFFECTED_DAGS), "modes": MODES}
        setting["effective"] = {dag: effective_mode(setting, dag) for dag in AFFECTED_DAGS}
        return setting
    if conn is not None:
        return read(conn)
    with connection() as c:
        return read(c)


def set_processing_mode(mode, user, apply_to_dags=None):
    if mode not in MODES:
        raise ValueError(f"Unknown processing mode: {mode}")
    scope = list(AFFECTED_DAGS) if apply_to_dags is None else list(dict.fromkeys(apply_to_dags))
    unknown = [d for d in scope if d not in AFFECTED_DAGS]
    if unknown:
        raise ValueError(f"Processing mode cannot apply to: {', '.join(unknown)}")
    now = utc_now()
    with connection() as conn:  # one transaction: mode and scope always change together
        for key, value in ((KEY, mode), (SCOPE_KEY, json.dumps(scope))):
            conn.execute(
                """insert into platform_setting(key,value,updated_at,updated_by) values(?,?,?,?)
                   on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at,updated_by=excluded.updated_by""",
                (key, value, now, user))
    return get_processing_mode()
