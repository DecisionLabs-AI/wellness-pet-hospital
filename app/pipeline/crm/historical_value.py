"""Point-in-time observed pet-attributed Historical Value at invoice-item grain."""
from __future__ import annotations

import pandas as pd


def calculate(invoice_items: pd.DataFrame, completed_visits: pd.DataFrame, pet_keys: pd.Series) -> pd.DataFrame:
    """Aggregate net cents directly from unique invoice items, never via visits."""
    if invoice_items.invoice_item_id.duplicated().any():
        raise ValueError("Invoice items are not at primary invoice-item grain.")
    selected = set(pet_keys.astype(int))
    lines = invoice_items[invoice_items.pet_key.isin(selected)].copy()
    completed = completed_visits[completed_visits.pet_key.isin(selected)].copy()
    value = lines.groupby("pet_key", as_index=False).agg(
        total_historical_revenue_cents=("net_amount_cents", "sum"),
        historical_transaction_line_count=("invoice_item_id", "count"),
        last_historical_transaction_date=("invoice_date", "max"),
    )
    visits = completed.groupby("pet_key", as_index=False).agg(historical_completed_visit_count=("visit_id", "nunique"))
    result = pd.DataFrame({"pet_key": sorted(selected)}).merge(value, on="pet_key", how="left").merge(visits, on="pet_key", how="left")
    result["total_historical_revenue_cents"] = result.total_historical_revenue_cents.fillna(0).astype(int)
    result["total_historical_revenue"] = result.total_historical_revenue_cents / 100.0
    result["historical_transaction_line_count"] = result.historical_transaction_line_count.fillna(0).astype(int)
    result["historical_completed_visit_count"] = result.historical_completed_visit_count.fillna(0).astype(int)
    result["average_historical_revenue_per_completed_visit"] = result.total_historical_revenue / result.historical_completed_visit_count.replace(0, float("nan"))
    result["value_attribution_missing"] = (result.historical_transaction_line_count == 0).astype(int)
    result["last_historical_transaction_date"] = result.last_historical_transaction_date.astype(str).replace("NaT", "Not available")
    return result
