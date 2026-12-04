"""Schema registry and row-level validation shared by the demo DAGs."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path


SCHEMA_PATH = Path(__file__).with_name("schemas.json")


@lru_cache(maxsize=1)
def registry() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def entity_schema(entity: str) -> dict:
    try:
        return registry()[entity]
    except KeyError as exc:
        raise ValueError(f"No schema registered for entity: {entity}") from exc


def validate_header(entity: str, actual_headers: list[str]) -> None:
    schema = entity_schema(entity)
    expected = list(schema["columns"])
    duplicates = sorted({name for name in actual_headers if actual_headers.count(name) > 1})
    missing = [name for name in expected if name not in actual_headers]
    extra = [name for name in actual_headers if name not in expected]
    wrong_order = not missing and not extra and actual_headers != expected
    if (
        duplicates
        or missing
        or wrong_order
        or (extra and not schema.get("allow_extra_columns", False))
    ):
        messages = []
        if duplicates:
            messages.append(f"duplicate={duplicates}")
        if missing:
            messages.append(f"missing={missing}")
        if extra:
            messages.append(f"unexpected={extra}")
        if wrong_order:
            messages.append("column_order_does_not_match_contract")
        raise ValueError(f"Schema mismatch for {entity}: " + "; ".join(messages))


def validate_rows(entity: str, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Validate required fields, types, lengths and duplicate PKs within one file."""
    schema = entity_schema(entity)
    return validate_contract_rows(schema, rows)


def validate_contract_rows(schema: dict, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Reuse the same type/null/length/key rules for source and analytical contracts."""
    columns = schema["columns"]
    primary_key = schema.get("primary_key", [])
    seen_keys: set[tuple] = set()
    valid_rows, invalid_rows = [], []

    for line_number, source in enumerate(rows, start=2):
        errors = []
        if source.get(None):
            errors.append("ROW:EXTRA_FIELDS")
        cleaned = {}
        for name, rules in columns.items():
            value = _normalize_value(source.get(name, ""), rules.get("type", "string"))
            cleaned[name] = value
            if value in (None, ""):
                if rules.get("required"):
                    errors.append(f"{name}:REQUIRED")
                continue
            if rules.get("max_length") and len(str(value)) > int(rules["max_length"]):
                errors.append(f"{name}:MAX_LENGTH_{rules['max_length']}")
            if not _matches_type(value, rules.get("type", "string")):
                errors.append(f"{name}:INVALID_{str(rules.get('type', 'string')).upper()}")
                continue
            allowed = rules.get("allowed_values")
            if allowed and str(value).upper() not in {str(item).upper() for item in allowed}:
                errors.append(f"{name}:NOT_ALLOWED")
            if rules.get("min") is not None and Decimal(str(value)) < Decimal(str(rules["min"])):
                errors.append(f"{name}:BELOW_MIN")
            if rules.get("max") is not None and Decimal(str(value)) > Decimal(str(rules["max"])):
                errors.append(f"{name}:ABOVE_MAX")

        key = tuple(cleaned.get(name, "") for name in primary_key)
        if primary_key and all(value not in (None, "") for value in key):
            if key in seen_keys:
                errors.append("PRIMARY_KEY:DUPLICATE_IN_FILE")
            else:
                seen_keys.add(key)

        if errors:
            invalid_rows.append(
                {**cleaned, "_row_number": line_number, "_error_codes": "|".join(errors)}
            )
        else:
            valid_rows.append(cleaned)
    return valid_rows, invalid_rows


def _matches_type(value, data_type: str) -> bool:
    text = str(value).strip()
    try:
        if data_type in {"integer", "bigint"}:
            int(text)
        elif data_type in {"decimal", "number", "numeric"}:
            if not Decimal(text).is_finite():
                return False
        elif data_type == "boolean":
            if text.lower() not in {"true", "false", "1", "0", "yes", "no", "y", "n"}:
                return False
        elif data_type == "date":
            date.fromisoformat(text)
        elif data_type in {"timestamp", "datetime"}:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
        else:
            str(value)
    except (ValueError, TypeError, InvalidOperation):
        return False
    return True


def _normalize_value(value, data_type: str):
    """Apply conservative STG cleaning without changing business meaning."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"null", "none", "n/a", "na"}:
        return ""
    if not text:
        return ""
    try:
        if data_type in {"integer", "bigint"}:
            return str(int(text))
        if data_type in {"decimal", "number", "numeric"}:
            number = Decimal(text)
            return format(number, "f") if number.is_finite() else text
        if data_type == "boolean":
            if text.lower() in {"true", "1", "yes", "y"}:
                return "true"
            if text.lower() in {"false", "0", "no", "n"}:
                return "false"
        if data_type == "date":
            return date.fromisoformat(text).isoformat()
        if data_type in {"timestamp", "datetime"}:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat()
    except (ValueError, TypeError, InvalidOperation):
        return text
    return text
