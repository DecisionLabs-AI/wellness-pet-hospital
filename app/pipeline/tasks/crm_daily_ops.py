"""Refresh follow-up eligibility without writing model scores or staff reviews.

Execution and publication are separate:
- Execution: validate coverage, recompute "returned since scoring" from the verified warehouse for load_date using a
  verified scoring snapshot (the active one, or for dates before its cutoff the newest verified historical snapshot
  whose cutoff is <= load_date), and save the result to queue_history/ (atomic write).
- Publication: the active queue.json is replaced only when the result belongs to the active snapshot and load_date is
  the same as or newer than the active queue date. An older date is a successful historical result that is NOT
  published ("Not published — newer active queue preserved"); the active queue is never overwritten by older data.
Scores, priorities, staff reviews and scoring snapshots are only read, never written.
"""

import hashlib
import json
from datetime import date
from pathlib import Path

from ...db import utc_now
from ..postgres_dwh import PostgresWarehouse, connect
from .dwh_to_crm import atomic_json, crm_root


def queue_for(manifest, root=None):
    path = (root or crm_root()) / "queue.json"
    if not path.exists():
        return None
    queue = json.loads(path.read_text())
    if queue["snapshot_id"] != manifest["snapshot_id"]:
        return None
    return queue


def publish_queue(root, manifest, load_date, returned, *, force=False):
    cutoff = manifest["score_as_of_date"]
    if load_date < cutoff or any(not cutoff < day <= load_date for day in returned.values()):
        raise ValueError("Queue dates are outside the verified scoring/operations window")
    previous = queue_for(manifest, root)
    payload = {"snapshot_id": manifest["snapshot_id"], "queue_as_of_date": load_date,
               "returned": returned}
    if previous:
        if previous["queue_as_of_date"] > load_date:
            raise ValueError("Cannot replace a newer CRM queue with older data")
        if not force and all(previous[key] == value for key, value in payload.items()):
            return False  # Incremental: identical queue, nothing to republish
    atomic_json(root / "queue.json", {**payload, "queue_updated_at": utc_now()})
    return True


PUBLICATION = {
    "PUBLISHED": "Published — active queue updated",
    "UNCHANGED": "Not republished — active queue already identical",
    "NOT_PUBLISHED_NEWER_ACTIVE": "Not published — newer active queue preserved",
    "NOT_PUBLISHED_HISTORICAL_SNAPSHOT": "Not published — historical scoring snapshot; active queue preserved",
}


def _valid_snapshot(manifest):
    return manifest.get("source_destination") == "postgres" and any(
        name in manifest.get("branch_name", "").casefold() for name in ("สุขุมวิท", "sukhumvit"))


def snapshot_for(load_date, root=None):
    """(frame, manifest, is_active). Active snapshot when load_date >= its cutoff; otherwise the newest VERIFIED
    historical snapshot with cutoff <= load_date (integrity-checked by the same loader). Never re-scores."""
    from dashboard.data_loader import load_published_snapshot, load_verified_snapshot

    root = root or crm_root()
    frame, _, manifest = load_published_snapshot(root)
    if not _valid_snapshot(manifest):
        raise ValueError("Publish a verified Sukhumvit PostgreSQL scoring snapshot first")
    if load_date >= manifest["score_as_of_date"]:
        return frame, manifest, True
    candidates = []
    for path in (root / "runs").glob("*/manifest.json"):
        try:
            stored = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        cutoff = stored.get("score_as_of_date") or stored.get("as_of_date")
        if stored.get("status") == "VERIFIED" and _valid_snapshot(stored) and cutoff and cutoff <= load_date:
            candidates.append((cutoff, stored.get("verified_at") or "", path.parent.name, path))
    for cutoff, _, run_id, path in sorted(candidates, reverse=True):
        try:
            pointer = {"run_id": run_id, "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            frame, _, manifest = load_verified_snapshot(root, pointer)  # re-verifies profile hash, policy, branch
        except (OSError, ValueError, KeyError):
            continue
        return frame, manifest, False
    raise ValueError(f"No verified scoring snapshot covers {load_date} (active scoring cutoff "
                     f"{manifest['score_as_of_date']}); scoring is never re-run by this DAG")


def save_history(root, manifest, load_date, returned, processing_mode):
    """Every successful computation is kept as a historical result (atomic write; recomputable artifact)."""
    path = Path(root) / "queue_history" / manifest["snapshot_id"] / f"{load_date}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, {"snapshot_id": manifest["snapshot_id"], "queue_as_of_date": load_date, "returned": returned,
                       "computed_at": utc_now(), "processing_mode": processing_mode})
    return path


def run(load_date, *, force=False):
    date.fromisoformat(load_date)
    frame, manifest, active_snapshot = snapshot_for(load_date)
    cutoff = manifest["score_as_of_date"]
    if load_date < cutoff:
        raise ValueError("Queue date is earlier than the scoring cutoff")
    warehouse = PostgresWarehouse()
    with connect(readonly=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '30s'")
        reports = warehouse.reports(conn)
        for table in ("fct_visits", "dim_date"):
            report = reports.get(table) or {}
            days = set(report.get("source_dates", []))
            required = (date.fromisoformat(load_date) - date.fromisoformat(cutoff)).days
            if (report.get("reconciliation_status") != "PASSED" or load_date not in days or
                    sum(cutoff < day <= load_date for day in days) != required):
                raise ValueError(f"{table} has incomplete verified coverage from score cutoff to queue date")
        returned = {
            f"PET_{int(row['pet_key']):05d}": row["returned_on"].isoformat()
            for row in conn.execute(f"""
                SELECT v.pet_key, MIN(d.full_date::date) AS returned_on
                FROM {warehouse.table('fct_visits')} v
                JOIN {warehouse.table('dim_date')} d ON d.date_key=v.visit_date_key
                WHERE d.full_date::date > %s AND d.full_date::date <= %s
                  AND v.visit_status='COMPLETED' AND v.branch_key=%s AND v.pet_key=ANY(%s)
                GROUP BY v.pet_key
            """, (date.fromisoformat(cutoff), date.fromisoformat(load_date),
                  manifest["branch_id"], [int(key) for key in frame.pet_key]))
        }
    mode = "FORCE_REPROCESS" if force else "INCREMENTAL"
    root = crm_root()
    # Execution succeeded (all validation above passed): keep the historical result first.
    history = save_history(root, manifest, load_date, returned, mode)
    active = (root / "queue.json")
    active_queue = json.loads(active.read_text()) if active.exists() else None
    if not active_snapshot:
        publication = "NOT_PUBLISHED_HISTORICAL_SNAPSHOT"
    elif queue_for(manifest, root) and queue_for(manifest, root)["queue_as_of_date"] > load_date:
        publication = "NOT_PUBLISHED_NEWER_ACTIVE"
    else:
        # Same or newer date for the active snapshot: publish atomically (publish_queue still refuses older data).
        publication = "PUBLISHED" if publish_queue(root, manifest, load_date, returned, force=force) else "UNCHANGED"
        active_queue = json.loads(active.read_text())
    executed = f"{len(frame) - len(returned)} actionable; {len(returned)} returned after scoring"
    return {"source_rows": len(frame), "loaded_rows": len(frame), "rejected_rows": 0,
            "reconciliation_status": "PASSED", "status": "SKIPPED" if publication == "UNCHANGED" else "SUCCESS",
            "snapshot_id": manifest["snapshot_id"], "target_path": str(history),
            "returned_pets": len(returned),
            "actionable_pets": len(frame) - len(returned),
            "processing_mode": mode,
            "publication_status": publication, "publication": PUBLICATION[publication],
            "active_queue_as_of_date": (active_queue or {}).get("queue_as_of_date"),
            "active_snapshot": active_snapshot, "history_path": str(history),
            "message": f"Execution SUCCESS: {executed} · Publication: {PUBLICATION[publication]}"
                       + (f" (active queue {active_queue['queue_as_of_date']})" if publication == "NOT_PUBLISHED_NEWER_ACTIVE" else "")}
