"""Validation flow.

1. Load the entity schema.
2. Validate the header.
3. Validate required fields, data types, and lengths.
4. Detect duplicate primary keys within the source file.
5. Separate ``valid_rows`` and ``invalid_rows``.
6. Validate foreign keys and business reconciliation in the Core transformation.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping

from pydantic import TypeAdapter, ValidationError


SCHEMA_DIRECTORY = Path(__file__).parent / "schemas"

TYPE_ADAPTERS = {
    "boolean": TypeAdapter(bool),
    "date": TypeAdapter(date),
    "decimal": TypeAdapter(Decimal),
    "integer": TypeAdapter(int),
    "string": TypeAdapter(str),
    "timestamp": TypeAdapter(datetime),
}


class HeaderValidationError(ValueError):
    """Raised when a source file does not match its configured columns."""


def load_schema(entity: str, schema_directory: Path = SCHEMA_DIRECTORY) -> dict[str, Any]:
    """Load the validation contract for an entity."""
    schema_path = schema_directory / f"{entity}.json"
    if not schema_path.is_file():
        raise FileNotFoundError(f"Schema not found for entity '{entity}': {schema_path}")

    with schema_path.open(encoding="utf-8") as schema_file:
        return json.load(schema_file)


def validate_headers(headers: Iterable[str] | None, schema: Mapping[str, Any]) -> None:
    """Require the CSV header to match the configured source contract."""
    actual = set(headers or [])
    expected = set(schema["columns"])
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)

    errors = []
    if missing:
        errors.append(f"missing columns: {', '.join(missing)}")
    if unexpected and not schema.get("allow_extra_columns", False):
        errors.append(f"unexpected columns: {', '.join(unexpected)}")

    if errors:
        raise HeaderValidationError("; ".join(errors))


def validate_rows(
    rows: Iterable[Mapping[str, Any]],
    schema: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and coerce rows, returning accepted and quarantined records."""
    valid_rows: list[dict[str, Any]] = []
    invalid_rows: list[dict[str, Any]] = []
    primary_key = tuple(schema.get("primary_key", []))
    seen_keys: set[tuple[Any, ...]] = set()

    for row_number, source_row in enumerate(rows, start=2):
        converted: dict[str, Any] = {}
        errors: list[dict[str, str]] = []

        for column_name, rules in schema["columns"].items():
            value = source_row.get(column_name)

            if value is None or (isinstance(value, str) and value.strip() == ""):
                if rules.get("required", False):
                    errors.append(
                        {
                            "column": column_name,
                            "code": "REQUIRED",
                            "message": "value is required",
                        }
                    )
                converted[column_name] = None
                continue

            type_name = rules["type"]
            adapter = TYPE_ADAPTERS.get(type_name)
            if adapter is None:
                raise ValueError(f"Unsupported type '{type_name}' for column '{column_name}'")

            try:
                parsed_value = adapter.validate_python(value)
                max_length = rules.get("max_length")
                if max_length is not None and len(str(parsed_value)) > max_length:
                    raise ValueError(f"length exceeds {max_length}")
                converted[column_name] = parsed_value
            except (TypeError, ValueError, ValidationError) as error:
                errors.append(
                    {
                        "column": column_name,
                        "code": "INVALID_VALUE",
                        "message": str(error),
                    }
                )

        if not errors and primary_key:
            key = tuple(converted.get(column) for column in primary_key)
            if key in seen_keys:
                errors.append(
                    {
                        "column": ",".join(primary_key),
                        "code": "DUPLICATE_KEY",
                        "message": f"duplicate key within source file: {key}",
                    }
                )
            else:
                seen_keys.add(key)

        if errors:
            invalid_rows.append(
                {
                    "row_number": row_number,
                    "record": dict(source_row),
                    "errors": errors,
                }
            )
        else:
            valid_rows.append(converted)

    return valid_rows, invalid_rows
