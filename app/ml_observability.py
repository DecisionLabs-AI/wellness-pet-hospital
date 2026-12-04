"""Read-only ML observability for the frozen Random Forest V4 (Sukhumvit).

Everything here comes from real artifacts: the model file and its saved
evaluation table (historical), and hash-verified scoring snapshots (current).
Nothing is trained, scheduled, drift-tested or simulated.
"""

from __future__ import annotations

import csv
import json
import math
from functools import lru_cache
from pathlib import Path

from .db import rows
from .pipeline.crm.config import (
    HIGH_RISK_THRESHOLD, HIGH_VALUE_THRESHOLD, MODEL_ARTIFACT, POLICY_VERSION,
)
from .pipeline.registry import SCORE_ID
from .pipeline.tasks.dwh_to_crm import crm_root, digest

MODEL_COMPARISON = MODEL_ARTIFACT.parent / "model_comparison.csv"
MODEL_VERSION = "Random Forest V4"
GROUPS = ("P1", "P2", "P3", "P4")
HOLDOUT_SPLITS = ("test", "validation")  # test is the final holdout


def _number(value):
    return float(value) if value not in (None, "") else None


@lru_cache(maxsize=4)
def _artifact_summary(sha256: str) -> dict:
    """Load the saved artifact once per file version; never fit or modify it."""
    from .pipeline.crm.model_inference import load_v4_model

    try:
        artifact = load_v4_model(MODEL_ARTIFACT)
    except Exception as exc:  # report, don't crash the page
        return {"error": f"{type(exc).__name__}: {exc}"[:240]}
    return {"threshold": float(artifact["threshold"]), "config": artifact["config"],
            "feature_count": len(artifact["features"]), "features": list(artifact["features"])}


def model_evidence() -> dict:
    sha256 = digest(MODEL_ARTIFACT)
    artifact = _artifact_summary(sha256)
    holdout = []
    if MODEL_COMPARISON.is_file():
        with MODEL_COMPARISON.open(newline="", encoding="utf-8") as source:
            for record in csv.DictReader(source):
                if record["model"] == "random_forest" and record["split"] in HOLDOUT_SPLITS:
                    holdout.append({
                        "split": record["split"], "observations": int(record["observations"]),
                        "positives": int(record["positives"]), "positive_rate_pct": _number(record["positive_rate_pct"]),
                        "threshold": _number(record["threshold"]), "precision": _number(record["precision"]),
                        "recall": _number(record["recall"]), "f1": _number(record["f1"]),
                        "pr_auc": _number(record["pr_auc"]), "config": json.loads(record["selected_config"]),
                    })
    holdout.sort(key=lambda item: HOLDOUT_SPLITS.index(item["split"]))
    # The saved metrics only describe this artifact if its config and threshold match.
    matches = bool(holdout) and "error" not in artifact and all(
        item["config"] == artifact["config"] and math.isclose(item["threshold"], artifact["threshold"], rel_tol=0, abs_tol=1e-9)
        for item in holdout)
    return {"model_version": MODEL_VERSION, "artifact_sha256": sha256, "artifact": {
                key: artifact.get(key) for key in ("threshold", "config", "feature_count", "error")},
            "holdout": holdout, "holdout_matches_artifact": matches,
            "holdout_source": MODEL_COMPARISON.name,
            "policy": {"version": POLICY_VERSION, "high_risk_threshold": HIGH_RISK_THRESHOLD,
                       "high_value_threshold": HIGH_VALUE_THRESHOLD}}


def _histogram(values, bins=10):
    counts = [0] * bins
    for value in values:
        counts[min(int(value * bins), bins - 1)] += 1
    return counts


def _spread(series):
    return {"min": float(series.min()), "median": float(series.median()),
            "mean": float(series.mean()), "max": float(series.max())} if len(series) else None


def _distribution(priority, profile) -> dict:
    cohorts = {"sukhumvit": profile, "all_scored": priority}
    result = {"bins": [{"low": i / 10, "high": (i + 1) / 10} for i in range(10)], "cohorts": {}}
    hist = {}
    for name, frame in cohorts.items():
        risk = frame.predicted_personalized_nonreturn_risk.astype(float)
        hist[name] = _histogram(risk)
        result["cohorts"][name] = {
            "pets": len(frame), "risk": _spread(risk),
            "at_or_above_policy_threshold": int((risk >= HIGH_RISK_THRESHOLD).sum()),
            "priority_counts": {group: int(frame.priority_group.eq(group).sum()) for group in GROUPS},
            "histogram": hist[name]}
    return result


def _feature_quality(root_path: Path, features, ineligible_reason_counts) -> dict:
    import numpy as np
    import pandas as pd

    eligible = pd.read_csv(root_path / "eligible_pet_features.csv", keep_default_na=False)
    table, missing_cells, nonfinite_cells = [], 0, 0
    for name in features:
        column = pd.to_numeric(eligible[name].replace("", np.nan), errors="coerce") if name in eligible else None
        if column is None:
            table.append({"feature": name, "present": False})
            continue
        missing = int(column.isna().sum())
        bad = int((~np.isfinite(column.dropna())).sum())
        missing_cells += missing
        nonfinite_cells += bad
        finite = column[np.isfinite(column)]
        table.append({"feature": name, "present": True, "missing": missing, "non_finite": bad,
                      "min": float(finite.min()) if len(finite) else None,
                      "median": float(finite.median()) if len(finite) else None,
                      "max": float(finite.max()) if len(finite) else None})
    return {"eligible_pets": len(eligible), "features_checked": len(features),
            "features_present": sum(item["present"] for item in table), "missing_cells": missing_cells,
            "non_finite_cells": nonfinite_cells, "ineligible_reasons": ineligible_reason_counts, "features": table}


def _cohort_feature_quality(profile, features) -> dict:
    """Completeness of the model inputs for the Sukhumvit cohort only (read from the published profile)."""
    import numpy as np
    import pandas as pd

    missing_cells = non_finite = present = 0
    for name in features:
        if name not in profile:
            missing_cells += len(profile)
            continue
        present += 1
        column = pd.to_numeric(profile[name].replace("", np.nan), errors="coerce")
        missing_cells += int(column.isna().sum())
        non_finite += int((~np.isfinite(column.dropna())).sum())
    cells = len(profile) * len(features)
    return {"pets": len(profile), "features_checked": len(features), "features_present": present,
            "missing_cells": missing_cells, "non_finite_cells": non_finite,
            "completeness": (1 - (missing_cells + non_finite) / cells) if cells else None}


def _validation(manifest, snapshot_path, priority, profile, eligible_n, ineligible_n, candidates, current_model_sha):
    """Re-derive the publication gates from the snapshot files; no result is stored or assumed."""
    expected = [
        "P1" if r >= HIGH_RISK_THRESHOLD and v >= HIGH_VALUE_THRESHOLD else
        "P2" if r >= HIGH_RISK_THRESHOLD else "P3" if v >= HIGH_VALUE_THRESHOLD else "P4"
        for r, v in zip(priority.predicted_personalized_nonreturn_risk.astype(float),
                        priority.total_historical_revenue.astype(float))]
    risk = priority.predicted_personalized_nonreturn_risk.astype(float)
    source_status = json.loads((snapshot_path / "source_status.json").read_text())
    exclusions = manifest["counts"]["excluded_from_branch"]
    checks = [
        ("Candidate Pets = eligible + ineligible", candidates == eligible_n + ineligible_n,
         f"{candidates:,} = {eligible_n:,} + {ineligible_n:,}"),
        ("Every eligible Pet is scored", eligible_n == len(priority), f"{eligible_n:,} eligible, {len(priority):,} scored"),
        ("Sukhumvit cohort + exclusions = scored", len(profile) + exclusions == len(priority),
         f"{len(profile):,} + {exclusions:,} = {len(priority):,}"),
        ("One row per Pet, stable identity", not priority.pet_key.duplicated().any()
         and priority.anonymous_pet_id.tolist() == [f"PET_{int(k):05d}" for k in priority.pet_key], "pet_key unique; PET_xxxxx matches"),
        ("Risk scores are finite and within 0–1", bool(risk.between(0, 1).all()),
         f"min {risk.min():.3f} · max {risk.max():.3f}"),
        ("P1–P4 follow the frozen risk × value policy", priority.priority_group.tolist() == expected,
         f"risk ≥ {HIGH_RISK_THRESHOLD:.4f}, value ≥ {HIGH_VALUE_THRESHOLD:,.0f}"),
        ("Model file matches the file that scored this snapshot", manifest.get("model_sha256") == current_model_sha,
         "SHA-256 of the artifact on disk vs snapshot manifest"),
        ("Source DWH snapshot verified", source_status.get("status") == "VERIFIED",
         f"{(source_status.get('source_database') or {}).get('engine', '—')} through {source_status.get('verified_cutoff', '—')}"),
    ]
    return [{"name": name, "status": "PASSED" if ok else "FAILED", "detail": detail} for name, ok, detail in checks]


def active_snapshot(root: Path) -> dict:
    import pandas as pd
    from dashboard.data_loader import load_verified_snapshot

    pointer_path = root / "latest.json"
    if not pointer_path.is_file():
        return {"status": "NO_SNAPSHOT", "reason": "No verified scoring snapshot has been published yet."}
    pointer = json.loads(pointer_path.read_text())
    try:
        profile, _, manifest = load_verified_snapshot(root, pointer)
    except Exception as exc:
        return {"status": "UNVERIFIED", "snapshot_id": pointer.get("run_id"), "reason": str(exc)[:240]}
    path = root / "runs" / pointer["run_id"]
    priority = pd.read_csv(path / "crm_priority.csv", keep_default_na=False)
    eligible = pd.read_csv(path / "eligible_pet_features.csv", keep_default_na=False, usecols=["pet_key"])
    ineligible = pd.read_csv(path / "ineligible_pets.csv", keep_default_na=False)
    candidates = pd.read_csv(path / "qualifying_visits_asof.csv", keep_default_na=False, usecols=["pet_key"]).pet_key.nunique()
    reasons = ineligible.ineligibility_reason.value_counts().to_dict() if "ineligibility_reason" in ineligible else {}
    features = _artifact_summary(digest(MODEL_ARTIFACT)).get("features") or []
    keys = ("snapshot_id", "score_as_of_date", "score_month", "scored_at", "verified_at", "model_version",
            "policy_version", "source_destination", "branch_name", "current_model_performance")
    return {"status": "VERIFIED", **{key: manifest.get(key) for key in keys}, "counts": manifest["counts"],
            "validation": _validation(manifest, path, priority, profile, len(eligible), len(ineligible),
                                      candidates, digest(MODEL_ARTIFACT)),
            "feature_quality": _feature_quality(path, features, reasons),
            "cohort_feature_quality": _cohort_feature_quality(profile, features),
            "distribution": _distribution(priority, profile)}


def scoring_history(root: Path, active_id: str | None) -> list[dict]:
    """Every preserved verified snapshot, newest scoring cutoff first; grouped by cutoff month."""
    history = []
    for manifest_path in sorted((root / "runs").glob("*/manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text())
            if manifest.get("status") != "VERIFIED":
                continue
            run_id = manifest["run_id"]
            cutoff = manifest.get("score_as_of_date") or manifest["as_of_date"]
            counts = manifest.get("counts", {})
            intact = digest(manifest_path.parent / "pet_single_view.csv") == manifest["files"]["pet_single_view.csv"]
        except (OSError, KeyError, ValueError):
            continue
        try:  # Sukhumvit cohort of this snapshot (the published dashboard profile)
            import pandas as pd
            cohort = pd.read_csv(manifest_path.parent / "pet_single_view.csv", keep_default_na=False,
                                 usecols=["priority_group", "predicted_personalized_nonreturn_risk"])
            cutoff_risk = float(manifest.get("risk_threshold", HIGH_RISK_THRESHOLD))
            sukhumvit = {"pets": len(cohort), "priority_counts": {g: int(cohort.priority_group.eq(g).sum()) for g in GROUPS},
                         "high_risk": int((cohort.predicted_personalized_nonreturn_risk.astype(float) >= cutoff_risk).sum())}
        except (OSError, ValueError):
            sukhumvit = None
        history.append({"sukhumvit": sukhumvit,
            "snapshot_id": manifest.get("snapshot_id", run_id), "score_month": manifest.get("score_month") or cutoff[:7],
            "score_as_of_date": cutoff, "scored_at": manifest.get("scored_at") or manifest.get("verified_at"),
            "source_destination": manifest.get("source_destination"), "scored_pets": counts.get("scored_pets"),
            "dashboard_pets": counts.get("dashboard_pets"), "priority_counts": counts.get("priority_counts", {}),
            "files_intact": intact, "active": run_id == active_id})
    history.sort(key=lambda item: (item["score_as_of_date"], item["scored_at"] or ""), reverse=True)
    return history


def evidence() -> dict:
    root = crm_root()
    active = active_snapshot(root)
    history = scoring_history(root, active.get("snapshot_id") if active["status"] == "VERIFIED" else None)
    last = rows("""SELECT run_id,status,load_date,started_at,finished_at,duration_ms,reconciliation_status,error_message
                   FROM pipeline_run WHERE dag_id=? ORDER BY started_at DESC LIMIT 1""", (SCORE_ID,))
    model = model_evidence()
    from .model_health import evaluate
    try:
        health = evaluate(root, active, model)
    except Exception as exc:  # never break the page; report that the evidence could not be assessed
        health = {"status": "INSUFFICIENT_EVIDENCE", "reasons": [f"Model health could not be assessed: {type(exc).__name__}"]}
    return {"model": model, "active": active, "history": history, "model_health": health,
            "last_scoring_run": last[0] if last else None}
