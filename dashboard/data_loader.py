"""Read only the hash-verified profile published by wph_dwh_to_crm."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)
BRANCH_NAME = os.environ.get("WPH_CRM_BRANCH_NAME", "Wellness Pet สาขาสุขุมวิท")
RISK_THRESHOLD = 0.6957092945101275
VALUE_THRESHOLD = 13625.00
REQUIRED = {
    "pet_key", "anonymous_pet_id", "anchor_date", "last_qualifying_visit_date", "branch_id", "branch_name",
    "predicted_personalized_nonreturn_risk", "total_historical_revenue", "priority_group", "priority_rank",
    "personalized_threshold_days", "days_since_last_visit_at_anchor", "median_visit_gap_days",
    "most_recent_three_gaps_days", "service_history_latest_5_catalog_items_asof_anchor",
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_published_snapshot(root=None):
    data_dir = Path(os.environ.get("WPH_DATA_DIR", ROOT / "data")).resolve()
    root = root or data_dir / "crm"
    pointer_path = root / "latest.json"
    if not pointer_path.is_file():
        raise FileNotFoundError("No verified CRM snapshot yet. Run wph_pet_model_score from the DAGs page first.")
    return load_verified_snapshot(root, json.loads(pointer_path.read_text()))


def load_verified_snapshot(root, pointer):
    run_id = pointer["run_id"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError("Invalid CRM snapshot reference")
    path = root / "runs" / run_id
    manifest_path = path / "manifest.json"
    if sha(manifest_path) != pointer["manifest_sha256"]:
        raise ValueError("CRM manifest checksum mismatch; refuse this publication")
    manifest = json.loads(manifest_path.read_text())
    if manifest["status"] != "VERIFIED" or manifest["run_id"] != run_id:
        raise ValueError("CRM publication has not passed verification")
    manifest.setdefault("snapshot_id", run_id)
    manifest.setdefault("score_as_of_date", manifest["as_of_date"])
    manifest.setdefault("scored_at", manifest.get("verified_at"))
    manifest.setdefault("model_version", "Random Forest V4")
    manifest.setdefault("score_month", manifest["score_as_of_date"][:7])
    if manifest["snapshot_id"] != run_id or manifest["score_as_of_date"] != manifest["as_of_date"]:
        raise ValueError("Invalid score snapshot identity or cutoff")
    profile_path = path / "pet_single_view.csv"
    if sha(profile_path) != manifest["files"]["pet_single_view.csv"]:
        raise ValueError("CRM profile changed after verification; rerun the CRM DAG")
    frame = pd.read_csv(profile_path, keep_default_na=False)
    missing = REQUIRED.difference(frame.columns)
    if missing:
        raise ValueError(f"Dashboard profile schema mismatch: {sorted(missing)}")
    if len(frame) != manifest["counts"]["dashboard_pets"] or frame.pet_key.duplicated().any():
        raise ValueError("Dashboard row count or unique Pet check failed")
    if frame.anonymous_pet_id.tolist() != [f"PET_{int(key):05d}" for key in frame.pet_key]:
        raise ValueError("Dashboard Pet key mapping changed")
    if not frame.anchor_date.eq(manifest["as_of_date"]).all():
        raise ValueError("Dashboard contains mixed as-of dates")
    for column in ("anchor_date", "last_qualifying_visit_date"):
        pd.to_datetime(frame[column], errors="raise")
    if (pd.to_datetime(frame.last_qualifying_visit_date) > pd.Timestamp(manifest["score_as_of_date"])).any():
        raise ValueError("A qualifying visit is after the scoring cutoff")
    if not frame.branch_id.eq(manifest["branch_id"]).all() or not frame.branch_name.eq(manifest["branch_name"]).all():
        raise ValueError("Dashboard branch attribution mismatch")
    risk = pd.to_numeric(frame.predicted_personalized_nonreturn_risk, errors="raise")
    value = pd.to_numeric(frame.total_historical_revenue, errors="raise")
    if value.isna().any() or value.isin([float("inf"), float("-inf")]).any():
        raise ValueError("Dashboard historical value must be finite")
    expected = ["P1" if r >= RISK_THRESHOLD and v >= VALUE_THRESHOLD else "P2" if r >= RISK_THRESHOLD
                else "P3" if v >= VALUE_THRESHOLD else "P4" for r, v in zip(risk, value)]
    if not risk.between(0, 1).all() or frame.priority_group.tolist() != expected:
        raise ValueError("Dashboard probability or frozen priority policy mismatch")
    frame["is_high_risk"] = risk.ge(RISK_THRESHOLD)
    frame["is_high_value"] = value.ge(VALUE_THRESHOLD)
    segments = frame.groupby("priority_group").agg(pets=("pet_key", "size"), historical_value=("total_historical_revenue", "sum"))
    segments = segments.reindex(["P1", "P2", "P3", "P4"], fill_value=0).reset_index()
    segments["average_historical_value"] = (segments.historical_value / segments.pets.replace(0, float("nan"))).fillna(0)
    return frame.sort_values("priority_rank").reset_index(drop=True), segments, manifest


def load_sukhumvit_snapshot():
    profiles, segments, _ = load_published_snapshot()
    return profiles, segments
