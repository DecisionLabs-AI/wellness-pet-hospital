"""Point-in-time V3.1 eligibility, threshold, and exact V4 feature calculation."""
from __future__ import annotations

import datetime as dt
from typing import Union

import numpy as np
import pandas as pd

from .config import IQR_SCALE, MINIMUM_PRIOR_GAPS


V4_FEATURES = [
    "days_since_last_visit_at_anchor", "historical_visit_count", "historical_gap_count", "observed_history_length_days",
    "historical_mean_gap_days", "historical_median_gap_days", "historical_stddev_gap_days", "historical_variance_gap_days2",
    "historical_mad_gap_days", "historical_iqr_gap_days", "scaled_iqr_days", "historical_gap_min_days",
    "historical_gap_max_days", "historical_gap_range_days", "most_recent_prior_gap_days", "recent_two_gap_median_days",
    "historical_gap_cv", "personalized_threshold_days", "days_until_personalized_threshold",
    "recency_to_personalized_threshold_ratio",
]


def _stats(gaps: list[int]) -> dict[str, float]:
    values = np.asarray(gaps, dtype=float)
    median = float(np.median(values))
    mean = float(np.mean(values))
    standard_deviation = float(np.std(values, ddof=1))
    iqr = float(np.quantile(values, .75) - np.quantile(values, .25))
    mad = float(np.median(np.abs(values - median)))
    return {
        "historical_mean_gap_days": mean,
        "historical_median_gap_days": median,
        "historical_stddev_gap_days": standard_deviation,
        "historical_variance_gap_days2": standard_deviation ** 2,
        "historical_mad_gap_days": mad,
        "historical_iqr_gap_days": iqr,
        "scaled_iqr_days": iqr / IQR_SCALE,
        "historical_gap_min_days": float(np.min(values)),
        "historical_gap_max_days": float(np.max(values)),
        "historical_gap_range_days": float(np.max(values) - np.min(values)),
        "most_recent_prior_gap_days": float(values[-1]),
        "recent_two_gap_median_days": float(np.median(values[-2:])),
        "historical_gap_cv": standard_deviation / mean if mean > 0 else np.nan,
    }


def build_features(qualifying_visits: pd.DataFrame, as_of_date: Union[str, dt.date]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return future-eligible candidates and unscored ineligible Pets.

    V3.1 uses a strict future crossing: a Pet strictly beyond its threshold at
    the as-of date is already known and is not eligible for an ML probability.
    Equality remains eligible because the crossing occurs on the next integer
    day. All visit data supplied to this function must already be <= as_of.
    """
    as_of = dt.date.fromisoformat(str(as_of_date))
    if qualifying_visits.duplicated("visit_id").any():
        raise ValueError("Qualifying visit input must be one row per visit.")
    eligible_rows, ineligible_rows = [], []
    for pet_key, group in qualifying_visits.groupby("pet_key", sort=True):
        dates = sorted(group.visit_date.tolist())
        gaps = [(dates[index] - dates[index - 1]).days for index in range(1, len(dates))]
        base = {
            "pet_key": int(pet_key), "anonymous_pet_id": f"PET_{int(pet_key):05d}",
            "qualifying_visit_count_asof": len(dates), "historical_gap_count": len(gaps),
            "last_qualifying_visit_date": dates[-1].isoformat(), "as_of_date": as_of.isoformat(),
        }
        if len(gaps) < MINIMUM_PRIOR_GAPS:
            ineligible_rows.append({**base, "eligibility_status": "INELIGIBLE", "ineligibility_reason": "insufficient_prior_gaps"})
            continue
        stats = _stats(gaps)
        if not np.isfinite(stats["scaled_iqr_days"]) or stats["scaled_iqr_days"] <= 0:
            ineligible_rows.append({**base, **stats, "eligibility_status": "INELIGIBLE", "ineligibility_reason": "zero_or_missing_prior_iqr"})
            continue
        recency = (as_of - dates[-1]).days
        threshold = stats["historical_median_gap_days"] + stats["scaled_iqr_days"]
        if recency > threshold:
            ineligible_rows.append({**base, **stats, "days_since_last_visit_at_anchor": recency, "personalized_threshold_days": threshold, "eligibility_status": "INELIGIBLE", "ineligibility_reason": "already_crossed_personalized_threshold_at_as_of"})
            continue
        candidate = {
            **base, **stats, "as_of_date": as_of.isoformat(), "eligibility_status": "ELIGIBLE",
            "days_since_last_visit_at_anchor": recency, "historical_visit_count": len(gaps) + 1,
            "observed_history_length_days": (dates[-1] - dates[0]).days,
            "personalized_threshold_days": threshold,
            "days_until_personalized_threshold": threshold - recency,
            "recency_to_personalized_threshold_ratio": recency / threshold,
            "minimum_visit_gap_days": stats["historical_gap_min_days"],
            "average_visit_gap_days": stats["historical_mean_gap_days"],
            "median_visit_gap_days": stats["historical_median_gap_days"],
            "visit_gap_variability_sd_days": stats["historical_stddev_gap_days"],
            "most_recent_three_gaps_days": "; ".join(str(value) for value in gaps[-3:]),
        }
        eligible_rows.append(candidate)
    eligible_columns = list(dict.fromkeys(["pet_key", "anonymous_pet_id", "qualifying_visit_count_asof",
        "last_qualifying_visit_date", "as_of_date", "eligibility_status", *V4_FEATURES,
        "minimum_visit_gap_days", "average_visit_gap_days", "median_visit_gap_days",
        "visit_gap_variability_sd_days", "most_recent_three_gaps_days"]))
    eligible = pd.DataFrame(eligible_rows, columns=eligible_columns)
    ineligible = pd.DataFrame(ineligible_rows) if ineligible_rows else pd.DataFrame(
        columns=["pet_key", "anonymous_pet_id", "as_of_date", "eligibility_status", "ineligibility_reason"])
    if not eligible.empty:
        missing = set(V4_FEATURES).difference(eligible.columns)
        if missing or not np.isfinite(eligible[V4_FEATURES].to_numpy(dtype=float)).all():
            raise ValueError(f"Eligible feature calculation is not V4-compatible; missing/nonfinite={sorted(missing)}")
    return eligible, ineligible
