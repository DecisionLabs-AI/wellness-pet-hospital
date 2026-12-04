"""Prepare an ISOLATED environment for the full-pipeline resume E2E test (never Drive, never Supabase).

Usage (environment must already point at the isolated data dir and a LOCAL disposable PostgreSQL):
    WPH_DATA_DIR=<tmp>/data WPH_POSTGRES_DSN=postgresql://...@127.0.0.1:<port>/<db> \
    PYTHONPATH=.:tests .venv-platform/bin/python scripts/e2e_resume_setup.py 2026-11-08 [--add-missing]

Writes a synthetic RAW batch (tests/support fixtures) for the load date WITHOUT visits.csv (to force a RAW → STG
failure), a synthetic CRM scoring snapshot fixture (score cutoff = load date - 1, clearly labelled as a fixture) so
CRM Daily Ops can run without model scoring, and creates the warehouse schema. `--add-missing` writes visits.csv;
`--raw-only` writes all 18 RAW files for another load date without touching the snapshot or schema.
"""

import hashlib
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from app.config import settings
from app.pipeline.registry import RAW_ENTITIES
from support import csv_text, valid_row

load_date = sys.argv[1]
data = Path(settings.data_dir).resolve()
host = urlparse(settings.postgres_dsn.get_secret_value()).hostname
if host not in {"127.0.0.1", "localhost"} or "scratchpad" not in str(data) and "/tmp" not in str(data):
    sys.exit("Refusing: E2E setup needs an isolated temp data dir and a LOCAL PostgreSQL.")
if settings.google_drive_raw_folder_id or settings.google_drive_stg_folder_id:
    sys.exit("Refusing: Drive folders are configured; clear WPH_GOOGLE_DRIVE_* for the isolated run.")

raw = data / "raw" / f"load_date={load_date}"
if "--raw-only" in sys.argv:  # all 18 RAW files for another load date; snapshot and schema untouched
    raw.mkdir(parents=True, exist_ok=True)
    for entity in RAW_ENTITIES:
        record = valid_row(entity)
        if entity == "invoice_items":
            record["total_amount"] = "90.00"
        (raw / f"{entity}.csv").write_text(csv_text(entity, [record]))
    print("RAW files:", len(list(raw.glob("*.csv"))), "for", load_date)
    sys.exit(0)
if "--add-missing" in sys.argv:
    (raw / "visits.csv").write_text(csv_text("visits"))
    print("wrote", raw / "visits.csv")
    sys.exit(0)

raw.mkdir(parents=True, exist_ok=True)
for entity in RAW_ENTITIES:
    if entity == "visits":
        continue  # missing on purpose -> RAW → STG fails for visits
    record = valid_row(entity)
    if entity == "invoice_items":
        record["total_amount"] = "90.00"
    (raw / f"{entity}.csv").write_text(csv_text(entity, [record]))
print("RAW files:", len(list(raw.glob("*.csv"))), "(visits.csv missing on purpose)")

# Synthetic scoring snapshot FIXTURE (not a model output): one pet, verified-format manifest.
cutoff = (date.fromisoformat(load_date) - timedelta(days=1)).isoformat()
run_id = f"e2e_fixture_snapshot__{cutoff}"
branch = "Wellness Pet สาขาสุขุมวิท (E2E fixture)"
folder = data / "crm" / "runs" / run_id
folder.mkdir(parents=True, exist_ok=True)
import pandas as pd  # noqa: E402

frame = pd.DataFrame([{
    "pet_key": int(valid_row("pets")["pet_id"]) if "pet_id" in valid_row("pets") else 1,
    "anonymous_pet_id": "PET_00001", "anchor_date": cutoff, "last_qualifying_visit_date": "2026-10-01",
    "branch_id": 1, "branch_name": branch, "predicted_personalized_nonreturn_risk": 0.9,
    "total_historical_revenue": 15000.0, "priority_group": "P1", "priority_rank": 1, "personalized_threshold_days": 60,
    "days_since_last_visit_at_anchor": 37, "median_visit_gap_days": 30, "most_recent_three_gaps_days": "30|30|30",
    "service_history_latest_5_catalog_items_asof_anchor": "fixture",
}])
frame["anonymous_pet_id"] = [f"PET_{int(k):05d}" for k in frame.pet_key]
(folder / "pet_single_view.csv").write_text(frame.to_csv(index=False))
sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
manifest = {"run_id": run_id, "snapshot_id": run_id, "status": "VERIFIED", "fixture": "E2E test only, not a model output",
            "as_of_date": cutoff, "score_as_of_date": cutoff, "scored_at": None, "model_version": "E2E fixture",
            "source_destination": "postgres", "branch_id": 1, "branch_name": branch,
            "files": {"pet_single_view.csv": sha(folder / "pet_single_view.csv")}, "counts": {"dashboard_pets": len(frame)}}
(folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
(data / "crm" / "latest.json").write_text(json.dumps({"run_id": run_id, "manifest_sha256": sha(folder / "manifest.json")}))
print("CRM fixture snapshot:", run_id)

from app.pipeline.postgres_dwh import PostgresWarehouse  # noqa: E402

PostgresWarehouse().initialize()
print("warehouse schema initialised:", settings.postgres_schema, "on", host)
