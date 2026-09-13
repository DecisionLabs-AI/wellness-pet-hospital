"""Checks for automatic T-1 source selection and backfill overrides."""

import sys
from datetime import date, datetime, timezone
from pathlib import Path


sys.path.insert(
    0,
    "/app" if Path("/app/main.py").is_file() else str(Path(__file__).resolve().parents[1]),
)

from main import (
    _build_core_object,
    _build_source_object,
    _resolve_entities,
    _resolve_load_date,
)


# 18:30 UTC is already 01:30 on the next calendar day in Bangkok.
bangkok_morning = datetime(2026, 9, 12, 18, 30, tzinfo=timezone.utc)
assert _resolve_load_date(
    override=None,
    timezone_name="Asia/Bangkok",
    now=bangkok_morning,
) == date(2026, 9, 12)

assert _resolve_load_date(
    override="2026-09-10",
    timezone_name="Asia/Bangkok",
    now=bangkok_morning,
) == date(2026, 9, 10)

assert _build_source_object(
    source_prefix="/raw/wellness_pet/",
    load_date=date(2026, 9, 12),
    entity="customers",
) == "raw/wellness_pet/load_date=2026-09-12/customers.csv"

assert _build_core_object(
    core_prefix="/core/wellness_pet/",
    load_date=date(2026, 9, 12),
    entity="customers",
) == "core/wellness_pet/load_date=2026-09-12/customers.parquet"

assert len(_resolve_entities(configured_entities="all", legacy_entity=None)) == 18
assert _resolve_entities(configured_entities="customers,pets", legacy_entity=None) == [
    "customers",
    "pets",
]

try:
    _resolve_load_date(
        override="12-09-2026",
        timezone_name="Asia/Bangkok",
        now=bangkok_morning,
    )
except RuntimeError as error:
    assert str(error) == "LOAD_DATE must use YYYY-MM-DD"
else:
    raise AssertionError("Invalid LOAD_DATE must fail")

print("Source selection test passed: automatic T-1 and explicit backfill")
