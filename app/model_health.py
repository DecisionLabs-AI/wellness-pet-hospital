"""Model Health & Retraining Decision for the frozen Random Forest V4 (read-only; evidence only, never acts).

Feature drift   : needs the TRAINING reference distribution. None exists (the artifact stores only the fitted pipeline,
                  feature list, threshold and config; no training feature table is in the repo or the handover), so it
                  is reported NOT_EVALUATED.
Prediction drift: PSI of current risk scores vs the earliest hash-verified scoring snapshot of the same model file and
                  branch; evaluated only against a LATER scoring month (monthly cadence of the monitoring spec).
Performance     : the documented V3.1 target used to train V4 (handover 07_documentation/personalized_target_v3_1_report.md
                  and personalized_ml_v4_report.md), applied to the active snapshot's scored pets with the same qualifying-
                  visit rule scoring uses. Metrics only when enough outcomes have matured (POLICY).
Retraining      : a recommendation for a human; nothing here retrains, schedules or changes scoring, CRM or thresholds.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from functools import lru_cache
from pathlib import Path

POLICY = {
    "status": "PROPOSED",
    "note": "Proposed policy, not validated. Retraining is a manual decision; nothing is triggered automatically.",
    "psi_bins": "10 equal-width risk bins on 0–1; empty bins floored at 0.0001",
    "psi_monitor": 0.10,       # handover 05_monitoring/model_monitoring.md: 0.10–0.20 review suggested (provisional)
    "psi_investigate": 0.20,   # above 0.20 investigation suggested (provisional)
    "performance_monitor_drop": 0.05,   # proposed: PR-AUC or F1 below the historical test result by ≥ 0.05
    "performance_review_drop": 0.10,    # proposed: by ≥ 0.10
    "min_matured_share": 0.80,          # user decision 2026-11-27
    "min_matured_pets": 100,            # user decision 2026-11-27
}

TARGET_DEFINITION = {
    "name": "V3.1 personalized deadline crossing (target of Random Forest V4)",
    "sources": ["Handover 07_documentation/personalized_target_v3_1_report.md",
                "Handover 07_documentation/personalized_ml_v4_report.md",
                "Handover 05_monitoring/model_monitoring.md"],
    "qualifying_visit": "COMPLETED visit with a SERVICE invoice line (same query as scoring; all branches)",
    "eligibility": "≥ 4 prior gaps, positive prior IQR, not already beyond the threshold at the anchor (as scored)",
    "threshold": "median prior gap + IQR / 1.349 (personalized_threshold_days of the snapshot)",
    "negative": "0 · a qualifying visit on or before last visit + floor(threshold) days",
    "positive": "1 · no qualifying visit by the crossing day, last visit + floor(threshold) + 1",
    "censored": "unresolved when verified data ends before either event; never labelled 0, excluded from metrics",
    "training_scope": "V4 trained only on resolved, non-censored outcomes (train 1,656 · test 1,417 pet-anchors)",
}

FEATURE_DRIFT_REASON = ("Training reference distribution not available: the frozen model file stores only the fitted "
                        "pipeline, feature list, threshold and configuration, and no training feature table exists in the "
                        "repository or the handover package.")


def _psi(baseline, current, bins=10, floor=1e-4):
    def shares(values):
        counts = [0] * bins
        for value in values:
            counts[min(int(float(value) * bins), bins - 1)] += 1
        total = len(values) or 1
        return [max(count / total, floor) for count in counts], counts
    b, b_counts = shares(baseline)
    c, c_counts = shares(current)
    return sum((cv - bv) * math.log(cv / bv) for bv, cv in zip(b, c)), b_counts, c_counts


def _verified_scores(path: Path, manifest: dict):
    """Risk scores of every scored pet, only if crm_priority.csv matches its manifest hash."""
    import pandas as pd
    from .pipeline.tasks.dwh_to_crm import digest
    file = path / "crm_priority.csv"
    expected = (manifest.get("files") or {}).get("crm_priority.csv")
    if not expected or not file.is_file() or digest(file) != expected:
        return None
    return pd.read_csv(file, keep_default_na=False)


def _snapshot_meta(manifest, path):
    cutoff = manifest.get("score_as_of_date") or manifest.get("as_of_date")
    return {"snapshot_id": manifest.get("snapshot_id") or manifest.get("run_id"), "score_as_of_date": cutoff,
            "score_month": manifest.get("score_month") or (cutoff or "")[:7], "path": path}


def prediction_drift(root: Path, active_manifest: dict) -> dict:
    """Earliest verified snapshot (same model file and branch) as baseline vs the active snapshot."""
    active_path = root / "runs" / active_manifest["run_id"]
    current = _snapshot_meta(active_manifest, active_path)
    candidates = []
    for manifest_path in (root / "runs").glob("*/manifest.json"):
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, ValueError):
            continue
        if (manifest.get("status") == "VERIFIED" and manifest.get("model_sha256") == active_manifest.get("model_sha256")
                and manifest.get("branch_id") == active_manifest.get("branch_id")):
            meta = _snapshot_meta(manifest, manifest_path.parent)
            candidates.append((meta["score_as_of_date"] or "", manifest.get("verified_at") or "", meta, manifest))
    candidates.sort(key=lambda item: (item[0], item[1]))
    result = {"policy": "PSI on all scored pets' risk scores", "current": None, "baseline": None, "psi": None}
    current_scores = _verified_scores(active_path, active_manifest)
    if current_scores is None:
        return {**result, "status": "NOT_EVALUATED", "reason": "Active snapshot scores failed hash verification."}
    result["current"] = {k: current[k] for k in ("snapshot_id", "score_as_of_date", "score_month")} | {"pets": len(current_scores)}
    baseline = next(((meta, manifest) for _, _, meta, manifest in candidates
                     if _verified_scores(meta["path"], manifest) is not None), None)
    if not baseline:
        return {**result, "status": "NOT_EVALUATED", "reason": "No hash-verified baseline snapshot."}
    meta, manifest = baseline
    baseline_scores = _verified_scores(meta["path"], manifest)
    result["baseline"] = {k: meta[k] for k in ("snapshot_id", "score_as_of_date", "score_month")} | {
        "pets": len(baseline_scores), "rule": "Earliest verified snapshot scored by the same model file and branch"}
    if meta["score_month"] >= current["score_month"]:
        return {**result, "status": "NOT_EVALUATED",
                "reason": f"Baseline and current snapshots are both from {current['score_month']}; prediction drift is "
                          "assessed monthly against a later scoring month."}
    value, b_counts, c_counts = _psi(baseline_scores.predicted_personalized_nonreturn_risk.astype(float).tolist(),
                                     current_scores.predicted_personalized_nonreturn_risk.astype(float).tolist())
    band = ("INVESTIGATE" if value >= POLICY["psi_investigate"] else "MONITOR" if value >= POLICY["psi_monitor"] else "STABLE")
    return {**result, "status": band, "psi": round(value, 4), "baseline_counts": b_counts, "current_counts": c_counts}


QUALIFYING_SQL = """
    SELECT DISTINCT v.visit_id, v.pet_key, d.full_date::date AS visit_date
    FROM {visits} v JOIN {dates} d ON d.date_key=v.visit_date_key
    JOIN {lines} i ON i.visit_id=v.visit_id
    JOIN {dates} bill_date ON bill_date.date_key=i.invoice_date_key
    JOIN {products} p ON p.product_id=i.product_key
    WHERE d.full_date::date <= %s AND bill_date.full_date::date <= %s
      AND v.visit_status='COMPLETED' AND p.product_type='SERVICE' AND v.pet_key IS NOT NULL
"""
COVERAGE_TABLES = ("fct_visits", "fct_invoice_lines", "dim_date", "dim_product")


def _outcomes(active_manifest, scores, root):
    """Resolve the V3.1 outcome of every scored pet with verified warehouse data (read-only)."""
    import pandas as pd
    from .management import verified_coverage
    from .pipeline.postgres_dwh import PostgresWarehouse, connect
    from .pipeline.tasks.dwh_to_crm import digest

    cutoff = dt.date.fromisoformat(active_manifest.get("score_as_of_date") or active_manifest["as_of_date"])
    warehouse = PostgresWarehouse()
    with connect(readonly=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '60s'")
        reports = warehouse.reports(conn)
        coverage = verified_coverage(reports)
        if not coverage:
            return {"status": "NOT_EVALUATED", "reason": "Warehouse coverage is not fully verified."}
        coverage = dt.date.fromisoformat(coverage)
        needed = [(cutoff + dt.timedelta(days=i)).isoformat() for i in range(1, (coverage - cutoff).days + 1)]
        gaps = [table for table in COVERAGE_TABLES if any(day not in set(reports[table].get("source_dates", [])) for day in needed)]
        if gaps:
            return {"status": "NOT_EVALUATED", "reason": "Verified daily loads after the score cutoff are incomplete: " + ", ".join(gaps)}
        key = (active_manifest["run_id"], coverage.isoformat(),
               *(reports[t].get("verified_content_sha256") for t in COVERAGE_TABLES))
        return _resolve_cached(key, cutoff, coverage, root)


def label_outcomes(scores, first_return, coverage):
    """V3.1 labels: 0 = qualifying return on/before last visit + floor(threshold); 1 = crossing day reached without
    such a return; unresolved (censored) otherwise. Returns labels/scores of resolved pets and every crossing day."""
    labels, scores_out, crossings = [], [], []
    negative = positive = pending = 0
    for row in scores.itertuples():
        last = dt.date.fromisoformat(row.last_qualifying_visit_date)
        last_normal = last + dt.timedelta(days=math.floor(float(row.personalized_threshold_days)))
        crossing = last_normal + dt.timedelta(days=1)
        crossings.append(crossing)
        returned = first_return.get(int(row.pet_key))
        if returned and returned <= last_normal:
            label = 0
        elif coverage >= crossing:
            label = 1
        else:
            pending += 1
            continue
        negative += label == 0
        positive += label == 1
        labels.append(label)
        scores_out.append(float(row.predicted_personalized_nonreturn_risk))
    return labels, scores_out, crossings, negative, positive, pending


@lru_cache(maxsize=8)
def _resolve_cached(key, cutoff, coverage, root):
    import pandas as pd
    from .pipeline.postgres_dwh import PostgresWarehouse, connect
    from .pipeline.tasks.dwh_to_crm import digest

    run_path = Path(root) / "runs" / key[0]
    manifest = json.loads((run_path / "manifest.json").read_text())
    scores = _verified_scores(run_path, manifest)
    snapshot_visits_file = run_path / "qualifying_visits_asof.csv"
    if scores is None or digest(snapshot_visits_file) != manifest["files"].get("qualifying_visits_asof.csv"):
        return {"status": "NOT_EVALUATED", "reason": "Snapshot files failed hash verification."}
    warehouse = PostgresWarehouse()
    t = warehouse.table
    sql = QUALIFYING_SQL.format(visits=t("fct_visits"), dates=t("dim_date"), lines=t("fct_invoice_lines"), products=t("dim_product"))
    with connect(readonly=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '60s'")
        at_cutoff = conn.execute(sql, (cutoff, cutoff)).fetchall()
        current = conn.execute(sql, (coverage, coverage)).fetchall()
    # Integrity: the warehouse must still reproduce the exact qualifying visits this snapshot was scored from.
    snapshot = pd.read_csv(snapshot_visits_file, keep_default_na=False)
    if {(int(r["visit_id"]), int(r["pet_key"]), r["visit_date"].isoformat()) for r in at_cutoff} != \
            set(zip(snapshot.visit_id.astype(int), snapshot.pet_key.astype(int), snapshot.visit_date.astype(str))):
        return {"status": "NOT_EVALUATED", "reason": "The warehouse no longer reproduces the snapshot's qualifying visits at "
                                                      "the score cutoff; outcomes cannot be resolved consistently."}
    first_return = {}
    for record in current:
        if record["visit_date"] > cutoff:
            pet = int(record["pet_key"])
            first_return[pet] = min(first_return.get(pet, record["visit_date"]), record["visit_date"])
    labels, scores_out, crossings, negative, positive, pending = label_outcomes(scores, first_return, coverage)
    total = len(scores)
    crossings.sort()
    need = math.ceil(POLICY["min_matured_share"] * total)
    return {"status": "RESOLVED", "cutoff": cutoff.isoformat(), "coverage": coverage.isoformat(), "pets": total,
            "resolved": negative + positive, "negative": negative, "positive": positive, "pending": pending,
            "resolved_share": (negative + positive) / total if total else 0,
            "matured_share_guaranteed_by": crossings[need - 1].isoformat() if total and need else None,
            "labels": labels, "scores": scores_out,
            "integrity": f"Warehouse reproduces the snapshot's {len(snapshot):,} qualifying visits at the cutoff"}


def performance(root, active_manifest, model) -> dict:
    base = {"definition": TARGET_DEFINITION, "metrics": None}
    try:
        outcome = _outcomes(active_manifest, None, str(root))
    except Exception as exc:  # warehouse unavailable: report, never guess
        return {**base, "status": "NOT_EVALUATED", "reason": f"Outcomes could not be read: {type(exc).__name__}"}
    if outcome["status"] != "RESOLVED":
        return {**base, **outcome}
    public = {k: v for k, v in outcome.items() if k not in ("labels", "scores", "status")}
    enough = (outcome["resolved_share"] >= POLICY["min_matured_share"] and outcome["resolved"] >= POLICY["min_matured_pets"])
    if not enough:
        return {**base, **public, "status": "PENDING_OUTCOMES",
                "reason": f"{outcome['resolved']:,} of {outcome['pets']:,} outcomes resolved "
                          f"({outcome['resolved_share']:.1%}); needs ≥ {POLICY['min_matured_share']:.0%} and ≥ {POLICY['min_matured_pets']} pets."}
    from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score
    threshold = (model.get("artifact") or {}).get("threshold")
    labels, scores = outcome["labels"], outcome["scores"]
    predicted = [int(s >= threshold) for s in scores]
    metrics = {"pr_auc": float(average_precision_score(labels, scores)) if len(set(labels)) > 1 else None,
               "precision": float(precision_score(labels, predicted, zero_division=0)),
               "recall": float(recall_score(labels, predicted, zero_division=0)),
               "f1": float(f1_score(labels, predicted, zero_division=0)), "threshold": threshold}
    test = next((h for h in model.get("holdout", []) if h["split"] == "test"), None)
    drops = {k: round(test[k] - metrics[k], 4) for k in ("pr_auc", "f1") if test and metrics.get(k) is not None}
    worst = max(drops.values()) if drops else 0
    status = ("REVIEW" if worst >= POLICY["performance_review_drop"] else
              "MONITOR" if worst >= POLICY["performance_monitor_drop"] else "STABLE")
    return {**base, **public, "status": status, "metrics": metrics, "drop_vs_holdout_test": drops}


def labeled_data(perf, model) -> dict:
    train = None
    from .ml_observability import MODEL_COMPARISON
    import csv
    if MODEL_COMPARISON.is_file():
        with MODEL_COMPARISON.open(newline="", encoding="utf-8") as source:
            train = next((int(r["observations"]) for r in csv.DictReader(source)
                          if r["model"] == "random_forest" and r["split"] == "train"), None)
    resolved = perf.get("resolved")
    return {"resolved_new_labels": resolved, "training_observations": train,
            "status": "NOT_EVALUATED" if resolved is None else ("SUFFICIENT" if train and resolved >= train else "INSUFFICIENT"),
            "rule": "Proposed: at least as many new resolved labels as the training set"}


def retraining_status(feature, prediction, perf, data) -> dict:
    reasons = []
    perf_state, pred_state = perf["status"], prediction["status"]
    if perf_state == "REVIEW":
        reasons.append("Performance is ≥ 0.10 below the historical test result.")
        return {"status": "REVIEW_FOR_RETRAINING", "reasons": reasons + ([] if data["status"] == "SUFFICIENT" else
                ["Not enough new resolved labels yet for a retraining dataset."])}
    if perf_state == "MONITOR":
        reasons.append("Performance is 0.05–0.10 below the historical test result.")
    if pred_state in ("MONITOR", "INVESTIGATE"):
        reasons.append(f"Risk score PSI {prediction['psi']:.3f} vs baseline ({pred_state.lower()}).")
    if reasons:
        return {"status": "MONITOR", "reasons": reasons}
    if perf_state == "STABLE":
        return {"status": "HEALTHY", "reasons": ["Matured performance is within tolerance and no drift signal is raised."]}
    missing = []
    if perf_state in ("PENDING_OUTCOMES", "NOT_EVALUATED"):
        missing.append("matured prediction outcomes")
    if pred_state == "NOT_EVALUATED":
        missing.append("a later monthly snapshot for prediction drift")
    if feature["status"] == "NOT_EVALUATED":
        missing.append("a training reference for feature drift")
    return {"status": "INSUFFICIENT_EVIDENCE", "reasons": ["Awaiting " + ", ".join(missing) + "."]}


def evaluate(root: Path, active: dict, model: dict) -> dict:
    feature = {"status": "NOT_EVALUATED", "reason": FEATURE_DRIFT_REASON, "baseline": None}
    if active.get("status") != "VERIFIED":
        return {"status": "INSUFFICIENT_EVIDENCE", "reasons": ["No verified scoring snapshot."], "policy": POLICY,
                "feature_drift": feature}
    run_id = json.loads((root / "latest.json").read_text())["run_id"]  # the verified active snapshot's folder
    manifest = json.loads((root / "runs" / run_id / "manifest.json").read_text())
    prediction = prediction_drift(root, manifest)
    perf = performance(root, manifest, model)
    data = labeled_data(perf, model)
    decision = retraining_status(feature, prediction, perf, data)
    return {**decision, "policy": POLICY, "feature_drift": feature, "prediction_drift": prediction,
            "performance": perf, "labeled_data": data,
            "model": {"version": model["model_version"], "artifact_sha256": model["artifact_sha256"], "frozen": True}}
