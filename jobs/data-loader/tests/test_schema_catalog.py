"""Verify that Source Contract V1 covers every mock-data entity."""

import json
from pathlib import Path


CONTAINER_SCHEMA_DIRECTORY = Path("/app/schemas")
SCHEMA_DIRECTORY = (
    CONTAINER_SCHEMA_DIRECTORY
    if CONTAINER_SCHEMA_DIRECTORY.is_dir()
    else Path(__file__).resolve().parents[1] / "schemas"
)
EXPECTED_ENTITIES = {
    "appointments",
    "branches",
    "breeds",
    "customers",
    "doctor_schedules",
    "employees",
    "invoice_items",
    "invoices",
    "payments",
    "pet_allergies",
    "pets",
    "prescription_items",
    "prescriptions",
    "products",
    "species",
    "vaccinations",
    "visit_queues",
    "visits",
}

actual_entities = {path.stem for path in SCHEMA_DIRECTORY.glob("*.json")}
assert actual_entities == EXPECTED_ENTITIES

for entity in sorted(EXPECTED_ENTITIES):
    schema = json.loads((SCHEMA_DIRECTORY / f"{entity}.json").read_text())
    assert schema["entity"] == entity
    assert schema["schema_version"] == "v1"
    assert schema["primary_key"]
    assert schema["columns"]

print("Schema catalog test passed: 18 Source Contract V1 entities")
