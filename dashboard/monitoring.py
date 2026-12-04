"""Evidence-aware monitoring states for the read-only dashboard demo.

No health conclusion is inferred from historical model-validation metrics.  Drift
and performance remain unassessed until the required comparable artifacts exist.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
MONITORING_BASELINE = Path(__file__).with_name("verified_monitoring_baseline.csv")
MATURED_OUTCOMES = Path(__file__).with_name("matured_outcome_labels.csv")

REQUIRED_SCHEMA = {
    "anonymous_pet_id", "anchor_date", "last_qualifying_visit_date",
    "predicted_personalized_nonreturn_risk", "total_historical_revenue",
    "priority_group", "personalized_threshold_days",
    "days_since_last_visit_at_anchor", "median_visit_gap_days",
}
DATE_COLUMNS = ("anchor_date", "last_qualifying_visit_date")
DRIFT_FEATURES = (
    "days_since_last_visit_at_anchor", "personalized_threshold_days",
    "median_visit_gap_days", "total_historical_revenue",
    "predicted_personalized_nonreturn_risk",
)


def _checked_at() -> datetime:
    """Record the actual time this in-process validation ran."""
    return datetime.now().astimezone()


def _stamp(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M %Z") if value else "Not Checked"


def _add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    # Monitoring dates do not need a day beyond the 28th because the check is
    # executed on the actual current date; this handles month-end safely.
    day = min(value.day, 28)
    return value.replace(year=year, month=month, day=day)


def assess_data_quality(profiles: pd.DataFrame) -> dict[str, Any]:
    """Validate the dashboard input snapshot at each actual dashboard refresh."""
    checked_at = _checked_at()
    missing_schema = sorted(REQUIRED_SCHEMA.difference(profiles.columns))
    duplicate_pet_ids = int(profiles["anonymous_pet_id"].duplicated().sum()) if "anonymous_pet_id" in profiles else None
    missing_by_field = {
        column: int(profiles[column].isna().sum())
        for column in REQUIRED_SCHEMA.intersection(profiles.columns)
    }
    invalid_dates: dict[str, int] = {}
    for column in DATE_COLUMNS:
        if column in profiles:
            invalid_dates[column] = int(pd.to_datetime(profiles[column], errors="coerce").isna().sum())
        else:
            invalid_dates[column] = len(profiles)
    issues: list[str] = []
    if missing_schema:
        issues.append("missing schema fields: " + ", ".join(missing_schema))
    if duplicate_pet_ids:
        issues.append(f"duplicate Pet IDs: {duplicate_pet_ids}")
    missing_fields = [f"{field}: {count}" for field, count in sorted(missing_by_field.items()) if count]
    if missing_fields:
        issues.append("missing required values — " + ", ".join(missing_fields))
    bad_dates = [f"{field}: {count}" for field, count in invalid_dates.items() if count]
    if bad_dates:
        issues.append("invalid dates — " + ", ".join(bad_dates))
    return {
        "status": "Checked — Review Suggested" if issues else "Checked — Passed",
        "checked_at": _stamp(checked_at),
        "next_review_due": "At next data refresh",
        "details": ("; ".join(issues) if issues else
                    f"Schema passed; 0 duplicate Pet IDs; 0 invalid dates; required dashboard fields complete ({len(profiles):,} rows checked)."),
    }


def assess_drift() -> dict[str, Any]:
    """Report only evidence that is available from distinct comparable snapshots.

    The project currently has no verified baseline + later monitoring snapshot in
    this dashboard folder.  Therefore this deliberately returns Not Assessed,
    rather than treating the current score population as its own baseline.
    """
    checked_at = _checked_at()
    if not MONITORING_BASELINE.is_file():
        return {
            "status": "Not Assessed",
            "checked_at": _stamp(checked_at),
            "next_review_due": _stamp(_add_months(checked_at, 1)),
            "details": "No verified baseline and distinct comparable monitoring snapshot are available. PSI was not calculated.",
            "policy": "Provisional PSI bands: <0.10 no material shift flagged; 0.10–0.20 review suggested; >0.20 investigation suggested. Any alert requires manual investigation, not automatic retraining.",
        }
    # A baseline file is intentionally not read as a substitute for a later
    # snapshot. A subsequent integration must provide the second population
    # with the same feature definitions before PSI can be calculated.
    return {
        "status": "Not Assessed",
        "checked_at": _stamp(checked_at),
        "next_review_due": _stamp(_add_months(checked_at, 1)),
        "details": "A baseline file exists, but no distinct comparable later snapshot was supplied. PSI was not calculated.",
        "policy": "Provisional PSI bands: <0.10 no material shift flagged; 0.10–0.20 review suggested; >0.20 investigation suggested. Any alert requires manual investigation, not automatic retraining.",
    }


def assess_performance() -> dict[str, Any]:
    """Only expose current performance after a fully matured label artifact exists."""
    checked_at = _checked_at()
    if not MATURED_OUTCOMES.is_file():
        return {
            "status": "Awaiting Matured Labels",
            "checked_at": _stamp(checked_at),
            "next_review_due": _stamp(_add_months(checked_at, 3)),
            "details": "No fully matured outcome-label artifact is available for this review window. Precision, Recall, F1 and PR-AUC are not shown.",
        }
    return {
        "status": "Awaiting Review",
        "checked_at": _stamp(checked_at),
        "next_review_due": _stamp(_add_months(checked_at, 3)),
        "details": "Matured labels are available but have not been validated for this dashboard release; no current performance metric is shown.",
    }


def collect_monitoring(profiles: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """Return display-ready, evidence-bounded monitoring results."""
    return {
        "data_quality": assess_data_quality(profiles),
        "drift": assess_drift(),
        "performance": assess_performance(),
        "policy": {
            "text": "Data Quality every refresh → Drift monthly → Performance every 3 months.",
            "drift_action": "Drift alert triggers manual investigation, not automatic retraining.",
            "drift_features": ", ".join(DRIFT_FEATURES),
        },
    }
