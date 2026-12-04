"""Frozen V5 Risk × Historical Value policy assignment."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import HIGH_RISK_THRESHOLD, HIGH_VALUE_THRESHOLD


def assign(scores: pd.DataFrame, value: pd.DataFrame) -> pd.DataFrame:
    frame = scores.merge(value, on="pet_key", how="left", validate="one_to_one")
    if frame.total_historical_revenue.isna().any():
        raise ValueError("Historical value could not link to every scored eligible Pet.")
    frame["risk_group"] = np.where(frame.predicted_personalized_nonreturn_risk >= HIGH_RISK_THRESHOLD, "High Risk", "Low Risk")
    frame["value_group"] = np.where(frame.total_historical_revenue >= HIGH_VALUE_THRESHOLD, "High Historical Value", "Low Historical Value")
    mapping = {
        ("High Risk", "High Historical Value"): ("P1", "Priority 1 — review first", "Manual review first — check consent and appropriate follow-up."),
        ("High Risk", "Low Historical Value"): ("P2", "Priority 2 — selective review", "Selective manual review — consider suitable reminder only."),
        ("Low Risk", "High Historical Value"): ("P3", "Priority 3 — protect / monitor", "Monitor and protect the relationship; no automated contact."),
        ("Low Risk", "Low Historical Value"): ("P4", "Priority 4 — monitor", "Monitor only; no automatic CRM action."),
    }
    assigned = [mapping[(row.risk_group, row.value_group)] for row in frame.itertuples()]
    frame[["priority_group", "priority_label", "recommended_review_action"]] = pd.DataFrame(
        assigned, index=frame.index, columns=["priority_group", "priority_label", "recommended_review_action"])
    order = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}
    frame["priority_order"] = frame.priority_group.map(order)
    frame = frame.sort_values(["priority_order", "predicted_personalized_nonreturn_risk", "total_historical_revenue", "pet_key"], ascending=[True, False, False, True]).reset_index(drop=True)
    frame["priority_rank"] = np.arange(1, len(frame) + 1)
    return frame


def group_summary(priority: pd.DataFrame) -> pd.DataFrame:
    if priority.empty:
        return pd.DataFrame(columns=["priority_group", "pets", "total_historical_revenue", "average_predicted_risk"])
    return priority.groupby(["priority_group", "priority_label", "risk_group", "value_group", "priority_order"], as_index=False).agg(
        pets=("pet_key", "nunique"), total_historical_revenue=("total_historical_revenue", "sum"),
        average_historical_revenue=("total_historical_revenue", "mean"), average_predicted_risk=("predicted_personalized_nonreturn_risk", "mean"),
    ).sort_values("priority_order")
