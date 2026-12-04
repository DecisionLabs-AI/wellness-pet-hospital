"""Validate STG/output schemas, transform, write DWH and reconcile persisted data.

SQLite is the default destination. Legacy destinations require explicit selection.
Success requires destination readback: business keys, rows, content and money.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

import requests

from ...config import settings
from ..schema import entity_schema, validate_contract_rows
from ..current_dwh import CurrentDwh


SOURCES = {
    "dim_date": ("visits", "invoices", "payments"),
    "dim_branch": ("branches",),
    "dim_customer": ("customers",),
    "dim_pet": ("pets", "species", "breeds", "visits"),
    "dim_employee": ("employees",),
    "dim_product": ("products",),
    "fct_visits": ("visits", "pets"),
    "fct_invoice_lines": ("invoice_items", "invoices"),
    "fct_payments": ("payments", "invoices"),
}

CONFLICT_KEYS = {
    "dim_date": "date_key",
    "dim_branch": "branch_id",
    "dim_customer": "customer_id",
    "dim_pet": "pet_id",
    "dim_employee": "employee_id",
    "dim_product": "product_id",
    "fct_visits": "visit_id",
    "fct_invoice_lines": "invoice_item_id",
    "fct_payments": "invoice_id",
}


def run(task_id: str, load_date: str, stg_store, mart_store, step=None, run_id=None, current_context=None) -> dict:
    destination = getattr(current_context, "destination", None) or settings.dwh_destination.lower()
    if destination in {"sqlite", "postgres"}:
        from ..sqlite_dwh import SQLiteCurrentDwh

        if destination == "postgres":
            from ..postgres_dwh import PostgresCurrentDwh
            current = current_context or PostgresCurrentDwh(stg_store, load_date)
        else:
            current = current_context or SQLiteCurrentDwh(stg_store, load_date)
        with step("BUILD_CURRENT") if step else nullcontext({}) as counts:
            proposal = current.prepare(task_id)
            counts.update(source_partitions=len(proposal["source_dates"]),
                          input_rows=proposal["input_rows"], expected_rows=len(proposal["rows"]))
        result = current.publish(task_id, proposal, run_id, step)
        uri = getattr(current, "source_uri", None) or stg_store.uri
        return {**result, "rejected_rows": 0, "reconciliation_status": "PASSED",
                "source_path": ", ".join(uri(f"load_date={day}/{name}.csv")
                                         for day in (proposal["source_dates"][0], proposal["source_dates"][-1])
                                         for name in SOURCES[task_id])}
    if destination not in {"drive", "local", "supabase"}:
        raise ValueError("Unknown DWH destination; choose sqlite, drive, local or supabase")
    current = (current_context or CurrentDwh(stg_store, mart_store, load_date)) if destination != "supabase" else None
    source_names = SOURCES[task_id]
    with step("READ_STG") if step else nullcontext({}) as counts:
        source = (current.sources([load_date], source_names)[load_date] if current
                  else {name: _read(stg_store, load_date, name) for name in source_names})
        source_rows = len(source[source_names[0]])
        counts["source_rows"] = source_rows
        if not source_rows:
            raise ValueError(f"Primary STG source contains no data: {source_names[0]}.csv")
    with step("TRANSFORM") if step else nullcontext({}) as counts:
        rows = _build(task_id, load_date, source)
        counts["output_rows"] = len(rows)
        if not rows:
            raise ValueError(f"Transformation produced no rows: {task_id}")
    with step("VALIDATE_DWH") if step else nullcontext({}) as counts:
        _validate_output(task_id, rows)
        expected_totals = _source_totals(task_id, source)
        if task_id != "dim_date" and len(rows) != source_rows:
            raise ValueError(f"Source/output row count mismatch for {task_id}")
        _compare_totals(expected_totals, _totals(task_id, rows))
        counts.update(source_rows=source_rows, expected_rows=len(rows), expected_totals=expected_totals)
    if current:
        with step("BUILD_CURRENT") if step else nullcontext({}) as counts:
            proposal = current.prepare(task_id)
            counts.update(source_partitions=len(proposal["source_dates"]),
                          input_rows=proposal["input_rows"], expected_rows=len(proposal["rows"]),
                          expected_totals=proposal["expected_totals"])
    if destination == "supabase" and not (settings.supabase_url and settings.supabase_service_role_key):
        raise ValueError("Supabase destination selected but credentials are not configured; nothing loaded")
    relative = f"load_date={load_date}/{task_id}.csv"
    if destination == "supabase":
        with step("UPSERT_SUPABASE") if step else nullcontext({}) as counts:
            _upsert(task_id, rows)
            counts["submitted_rows"] = len(rows)
        target = f"{settings.supabase_url.rstrip('/')}/rest/v1/{task_id}"
    else:
        with step("WRITE_DWH") if step else nullcontext({}) as counts:
            target = mart_store.write_text(relative, _to_csv(rows))
            counts["submitted_rows"] = len(rows)
    with step("READ_BACK_DWH") if step else nullcontext({}) as counts:
        if destination == "supabase":
            actual = _read_supabase(task_id, rows)
        else:
            reader = csv.DictReader(io.StringIO(mart_store.read_text(relative), newline=""))
            _check_columns(task_id, reader.fieldnames or [], _dwh_schemas()[task_id])
            actual = list(reader)
        counts.update(expected_rows=len(rows), actual_rows=len(actual))
    with step("RECONCILE_DWH") if step else nullcontext({}) as counts:
        actual_totals = _totals(task_id, actual)
        counts.update(source_rows=source_rows, expected_rows=len(rows), actual_rows=len(actual),
                      expected_totals=expected_totals, actual_totals=actual_totals)
        _validate_output(task_id, actual)
        if len(actual) != len(rows):
            raise ValueError(f"DWH readback row count mismatch for {task_id}: expected {len(rows)}, actual {len(actual)}")
        _compare_totals(expected_totals, actual_totals)
        if _content_hash(task_id, rows) != _content_hash(task_id, actual):
            raise ValueError(f"DWH readback content/business-key mismatch for {task_id}; inspect destination and retry")
        counts["reconciliation_status"] = "PASSED"
    report = {"table": task_id, "run_id": run_id, "load_date": load_date, "destination": destination,
              "source_rows": source_rows, "expected_rows": len(rows), "actual_rows": len(actual),
              "expected_totals": expected_totals, "actual_totals": actual_totals,
              "reconciliation_status": "PASSED", "verified_at": _now(),
              "verified_content_sha256": _content_hash(task_id, actual)}
    with step("WRITE_RECONCILIATION_REPORT") if step else nullcontext({}):
        mart_store.write_text(f"load_date={load_date}/{task_id}.reconciliation.json",
                              json.dumps(report, indent=2), mime_type="application/json")
    current_result = current.publish(task_id, proposal, run_id, step) if current else {}
    return {
        "source_rows": source_rows,
        "loaded_rows": len(actual),
        "rejected_rows": 0,
        "source_path": ", ".join(
            stg_store.uri(f"load_date={load_date}/{name}.csv") for name in source_names
        ),
        "target_path": target,
        "reconciliation_status": "PASSED",
        "message": f"Verified {len(actual)} destination rows; business keys, content and financial control totals match ({destination})",
        **current_result,
    }


def _read(store, load_date: str, entity: str, source_text=None) -> list[dict]:
    relative = f"load_date={load_date}/{entity}.csv"
    if source_text is None and not store.exists(relative):
        raise FileNotFoundError(f"Missing STG source: {store.uri(relative)}")
    reader = csv.DictReader(io.StringIO(source_text if source_text is not None else store.read_text(relative), newline=""))
    schema = entity_schema(entity)
    metadata = {
        "_batch_id": {"type": "string", "required": True},
        "_load_date": {"type": "date", "required": True},
        "_source_file": {"type": "string", "required": True},
        "_ingested_at": {"type": "timestamp", "required": True},
        "_schema_version": {"type": "string", "required": True},
        "_row_hash": {"type": "string", "required": True, "max_length": 64},
    }
    contract = {**schema, "columns": {**schema["columns"], **metadata}}
    _check_columns(f"STG {entity}", reader.fieldnames or [], contract)
    records = list(reader)
    if not records:
        raise ValueError(f"STG source contains no data: {entity}.csv")
    cleaned, invalid = validate_contract_rows(contract, records)
    _reject_invalid(f"STG {entity}", invalid)
    for line, record in enumerate(cleaned, start=2):
        if record["_load_date"] != load_date or record["_source_file"] != f"{entity}.csv":
            raise ValueError(f"STG {entity} row {line}: partition/source metadata mismatch")
        if record["_schema_version"] != schema.get("schema_version", "v1"):
            raise ValueError(f"STG {entity} row {line}: schema version mismatch")
        digest = record["_row_hash"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest.lower()):
            raise ValueError(f"STG {entity} row {line}: invalid _row_hash")
    return cleaned


@lru_cache(maxsize=1)
def _dwh_schemas():
    return json.loads(Path(__file__).parents[1].joinpath("dwh_schemas.json").read_text())


def _check_columns(name, actual, contract):
    expected = list(contract["columns"])
    missing, extra = sorted(set(expected) - set(actual)), sorted(set(actual) - set(expected))
    if missing or extra or len(actual) != len(set(actual)):
        raise ValueError(f"Schema mismatch for {name}: missing={missing}; unexpected={extra}; duplicate_headers={len(actual) != len(set(actual))}")


def _reject_invalid(name, invalid):
    if invalid:
        details = "; ".join(f"Row {r['_row_number']} | {r['_error_codes']}" for r in invalid[:10])
        raise ValueError(f"Schema validation failed for {name}: {len(invalid)} invalid row(s). {details}")


def _validate_output(task, rows):
    contract = _dwh_schemas()[task]
    for row in rows:
        _check_columns(task, list(row), contract)
    _, invalid = validate_contract_rows(contract, rows)
    _reject_invalid(task, invalid)


def _money(value):
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _source_totals(task, source):
    if task == "fct_payments":
        return {"paid_amount": str(sum((_money(r["amount"]) for r in source["payments"]), Decimal("0.00")))}
    if task == "fct_invoice_lines":
        totals = {k: Decimal("0.00") for k in ("gross_amount", "discount_amount", "net_amount", "cost_amount", "margin_amount")}
        for line, r in enumerate(source["invoice_items"], start=2):
            qty = Decimal(str(r["quantity"]))
            gross = _money(qty * Decimal(str(r["unit_price"])))
            discount, net = _money(r["discount_amount"]), _money(r["total_amount"])
            cost = _money(qty * Decimal(str(r["unit_cost"])))
            if gross - discount != net:
                raise ValueError(f"invoice_items row {line}: total_amount does not equal quantity × unit_price − discount_amount")
            for key, value in zip(totals, (gross, discount, net, cost, net - cost)):
                totals[key] += value
        return {k: str(v) for k, v in totals.items()}
    return {}


def _totals(task, rows):
    fields = {"fct_payments": ("paid_amount",),
              "fct_invoice_lines": ("gross_amount", "discount_amount", "net_amount", "cost_amount", "margin_amount")}.get(task, ())
    return {field: str(sum((_money(r.get(field)) for r in rows), Decimal("0.00"))) for field in fields}


def _compare_totals(expected, actual):
    if expected != actual:
        raise ValueError(f"Financial reconciliation failed: expected={expected}; actual={actual}")


def _content_hash(task, rows):
    # Hash normalized rows, not just totals: equal totals can hide changed/missing records.
    contract = _dwh_schemas()[task]
    normalized, invalid = validate_contract_rows(contract, rows)
    _reject_invalid(task, invalid)
    for row in normalized:
        for column, rules in contract["columns"].items():
            if rules["type"] == "decimal" and row[column] != "":
                row[column] = format(Decimal(row[column]).normalize(), "f")
    serialized = sorted(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in normalized)
    return hashlib.sha256("\n".join(serialized).encode("utf-8")).hexdigest()


def _read_supabase(task, expected):
    """Read back only this load's business keys, not the entire historical table."""
    keys = CONFLICT_KEYS[task].split(",")
    output = []
    headers = {"apikey": settings.supabase_service_role_key,
               "Authorization": f"Bearer {settings.supabase_service_role_key}"}
    for start in range(0, len(expected), 50):
        batch = expected[start:start + 50]
        filters = ["and(" + ",".join(f"{key}.eq.{row[key]}" for key in keys) + ")" for row in batch]
        params = {"select": ",".join(_dwh_schemas()[task]["columns"]),
                  "or": "(" + ",".join(filters) + ")", "limit": 1000, "offset": 0,
                  "order": ",".join(keys)}
        while True:
            response = requests.get(f"{settings.supabase_url.rstrip('/')}/rest/v1/{task}",
                                    params=params, headers=headers, timeout=30)
            if response.status_code != 200:
                raise RuntimeError(f"Supabase readback {task} failed ({response.status_code})")
            page = response.json()
            if not isinstance(page, list):
                raise ValueError(f"Invalid Supabase readback response for {task}")
            output.extend(page)
            if len(page) < 1000:
                break
            params["offset"] += len(page)
    return output


def _build(task: str, load_date: str, s: dict[str, list[dict]]) -> list[dict]:
    if task == "dim_date":
        values = {load_date}
        for row in s["visits"]:
            values.update(
                filter(None, (_date(row.get("check_in_at")), _date(row.get("follow_up_date"))))
            )
        for row in s["invoices"]:
            values.add(_date(row.get("invoice_date")))
        for row in s["payments"]:
            values.add(_date(row.get("paid_at")))
        return [_date_row(value) for value in sorted(values - {None})]
    if task == "dim_branch":
        return [
            {
                "branch_id": _int(r["branch_id"]),
                "branch_name": r["name"],
                "phone": r.get("phone") or None,
                "subdistrict": r.get("subdistrict") or None,
                "district": r.get("district") or None,
                "province": r.get("province") or None,
                "postal_code": r.get("postal_code") or None,
                "opened_date": _date(r.get("created_at")),
                "is_active": True,
            }
            for r in s["branches"]
        ]
    if task == "dim_customer":
        return [
            {
                "customer_id": _int(r["customer_id"]),
                "first_name": r["first_name"],
                "last_name": r.get("last_name") or None,
                "phone": r.get("phone") or None,
                "email": r.get("email") or None,
                "subdistrict": r.get("subdistrict") or None,
                "district": r.get("district") or None,
                "province": r.get("province") or None,
                "postal_code": r.get("postal_code") or None,
                "registered_date": _date(r.get("created_at")),
                "is_active": True,
            }
            for r in s["customers"]
        ]
    if task == "dim_pet":
        species = _index(s["species"], "species_id")
        breeds = _index(s["breeds"], "breed_id")
        visits: dict[str, list[str]] = {}
        for v in s["visits"]:
            if _date(v.get("check_in_at")):
                visits.setdefault(v["pet_id"], []).append(_date(v["check_in_at"]))
        output = []
        for r in s["pets"]:
            dates = sorted(visits.get(r["pet_id"], []))
            output.append(
                {
                    "pet_id": _int(r["pet_id"]),
                    "pet_name": r["name"],
                    "species_name": species.get(r.get("species_id"), {}).get("name"),
                    "breed_name": breeds.get(r.get("breed_id"), {}).get("name"),
                    "mixed_breed_detail": r.get("mixed_breed_detail") or None,
                    "sex": r.get("sex") or None,
                    "birth_date": _date(r.get("birth_date")),
                    "age_range": _age_range(r.get("birth_date"), load_date),
                    "color": r.get("color") or None,
                    "first_visit_date": dates[0] if dates else None,
                    "last_visit_date": dates[-1] if dates else None,
                }
            )
        return output
    if task == "dim_employee":
        return [
            {
                "employee_id": _int(r["employee_id"]),
                "employee_code": r["employee_code"],
                "full_name": r["full_name"],
                "employee_role": r.get("role", "").upper(),
                "license_no": r.get("license_no") or None,
                "specialty": r.get("specialty") or None,
                "home_branch_id": _int(r.get("branch_id")),
                "is_active": _bool(r.get("is_active")),
            }
            for r in s["employees"]
        ]
    if task == "dim_product":
        return [
            {
                "product_id": _int(r["product_id"]),
                "product_type": r.get("product_type", "").upper(),
                "sku": r["sku"],
                "product_name": r["name"],
                "generic_name": r.get("generic_name") or None,
                "active_ingredient": r.get("active_ingredient") or None,
                "strength": r.get("strength") or None,
                "dosage_form": r.get("dosage_form") or None,
                "pack_size": r.get("pack_size") or None,
                "unit": r.get("unit") or None,
                "standard_selling_price": _float(r.get("selling_price")),
                "is_active": _bool(r.get("is_active")),
            }
            for r in s["products"]
        ]
    if task == "fct_visits":
        pets = _index(s["pets"], "pet_id")
        now = _now()
        return [
            {
                "visit_id": _int(r["visit_id"]),
                "visit_date_key": _date_key(r.get("check_in_at")),
                "follow_up_date_key": _date_key(r.get("follow_up_date")),
                "branch_key": _int(r.get("branch_id")),
                "owner_customer_key": _int(pets.get(r.get("pet_id"), {}).get("customer_id")),
                "brought_by_customer_key": _int(pets.get(r.get("pet_id"), {}).get("customer_id")),
                "pet_key": _int(r.get("pet_id")),
                "doctor_employee_key": _int(r.get("treating_doctor_id")),
                "nurse_employee_key": _int(r.get("triage_nurse_id")),
                "brought_by_relationship": "OWNER",
                "visit_type": r.get("visit_type", "").upper(),
                "visit_status": r.get("status", "").upper(),
                "triage_level": r.get("triage_level") or None,
                "check_in_at": r.get("check_in_at") or None,
                "triaged_at": r.get("triaged_at") or None,
                "doctor_started_at": r.get("doctor_started_at") or None,
                "completed_at": r.get("completed_at") or None,
                "visit_count": 1,
                "wait_triage_minutes": _minutes(r.get("check_in_at"), r.get("triaged_at")),
                "wait_doctor_minutes": _minutes(r.get("triaged_at"), r.get("doctor_started_at")),
                "treatment_minutes": _minutes(r.get("doctor_started_at"), r.get("completed_at")),
                "total_visit_minutes": _minutes(r.get("check_in_at"), r.get("completed_at")),
                "temperature_c": _float(r.get("temperature_c")),
                "weight_kg": _float(r.get("weight_kg")),
                "heart_rate_bpm": _int(r.get("heart_rate_bpm")),
                "respiratory_rate_bpm": _int(r.get("respiratory_rate_bpm")),
                "loaded_at": now,
            }
            for r in s["visits"]
        ]
    if task == "fct_invoice_lines":
        invoices = _index(s["invoices"], "invoice_id")
        now = _now()
        output = []
        for r in s["invoice_items"]:
            inv = invoices.get(r.get("invoice_id"))
            if not inv:
                raise ValueError(f"invoice_id {r.get('invoice_id')} is missing from invoices")
            qty, price, cost, discount = map(
                _float,
                (
                    r.get("quantity"),
                    r.get("unit_price"),
                    r.get("unit_cost"),
                    r.get("discount_amount"),
                ),
            )
            gross = _money(Decimal(str(r["quantity"])) * Decimal(str(r["unit_price"])))
            net = _money(r.get("total_amount")) if r.get("total_amount") else gross - _money(discount)
            total_cost = _money(Decimal(str(r["quantity"])) * Decimal(str(r["unit_cost"])))
            output.append(
                {
                    "invoice_item_id": _int(r["invoice_item_id"]),
                    "invoice_id": _int(r["invoice_id"]),
                    "visit_id": _int(inv.get("visit_id")),
                    "invoice_date_key": _date_key(inv.get("invoice_date")),
                    "branch_key": _int(inv.get("branch_id")),
                    "bill_to_customer_key": _int(inv.get("customer_id")),
                    "pet_key": _int(inv.get("pet_id")),
                    "product_key": _int(r.get("product_id")),
                    "quantity": qty,
                    "unit_price": price,
                    "gross_amount": float(gross),
                    "discount_amount": discount,
                    "net_amount": float(net),
                    "unit_cost": cost,
                    "cost_amount": float(total_cost),
                    "margin_amount": float(net - total_cost),
                    "line_count": 1,
                    "loaded_at": now,
                }
            )
        return output
    if task == "fct_payments":
        invoices = _index(s["invoices"], "invoice_id")
        now = _now()
        output = []
        for r in s["payments"]:
            inv = invoices.get(r.get("invoice_id"))
            if not inv:
                raise ValueError(f"invoice_id {r.get('invoice_id')} is missing from invoices")
            customer = _int(inv.get("customer_id"))
            output.append(
                {
                    "invoice_id": _int(r["invoice_id"]),
                    "payment_date_key": _date_key(r.get("paid_at")),
                    "branch_key": _int(inv.get("branch_id")),
                    "bill_to_customer_key": customer,
                    "payer_customer_key": customer,
                    "payment_method": r.get("payment_method", "").upper(),
                    "payment_status": r.get("status", "").upper(),
                    "paid_amount": _float(r.get("amount")),
                    "payment_count": 1,
                    "loaded_at": now,
                }
            )
        return output
    raise ValueError(f"No transformation registered for {task}")


def _upsert(table: str, rows: list[dict]) -> None:
    url = f"{settings.supabase_url.rstrip('/')}/rest/v1/{table}"
    response = requests.post(
        url,
        params={"on_conflict": CONFLICT_KEYS[table]},
        json=rows,
        timeout=30,
        headers={
            "apikey": settings.supabase_service_role_key,
            "Authorization": f"Bearer {settings.supabase_service_role_key}",
            "Prefer": "resolution=merge-duplicates,return=minimal",
        },
    )
    if response.status_code not in {200, 201, 204}:
        raise RuntimeError(
            f"Supabase upsert {table} failed ({response.status_code}): {response.text[:500]}"
        )


def _to_csv(rows: list[dict]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _index(rows, key):
    return {str(row.get(key)): row for row in rows}


def _int(value):
    return int(value) if value not in (None, "") else None


def _float(value):
    return float(value) if value not in (None, "") else 0.0


def _bool(value):
    return str(value).lower() in {"true", "1", "yes", "y"}


def _date(value):
    return str(value)[:10] if value else None


def _date_key(value):
    return int(_date(value).replace("-", "")) if _date(value) else None


def _now():
    return datetime.now(timezone.utc).isoformat()


def _date_row(text: str) -> dict:
    current = date.fromisoformat(text)
    weekday = current.weekday() + 1
    return {
        "date_key": int(text.replace("-", "")),
        "full_date": text,
        "day_name": current.strftime("%A"),
        "day_of_week": weekday,
        "day_of_month": current.day,
        "week_of_year": current.isocalendar().week,
        "month_no": current.month,
        "month_name": current.strftime("%B"),
        "quarter_no": (current.month - 1) // 3 + 1,
        "year_no": current.year,
        "is_weekend": weekday >= 6,
        "is_public_holiday": False,
        "holiday_name": None,
    }


def _age_range(birth, load_date):
    if not birth:
        return None
    years = (date.fromisoformat(load_date) - date.fromisoformat(_date(birth))).days / 365.25
    if years < 1:
        return "<1"
    if years < 3:
        return "1-2"
    if years < 7:
        return "3-6"
    return "7+"


def _minutes(start, end):
    if not start or not end:
        return None
    try:
        return round(
            (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60, 2
        )
    except ValueError:
        return None
