"""Small repeatable test for the generic customer validator."""

import csv
import sys
from pathlib import Path

sys.path.insert(0, "/app")

from validator import load_schema, validate_headers, validate_rows


FIXTURES = Path(__file__).parent / "fixtures"


def read_csv(name: str):
    with (FIXTURES / name).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        rows = list(reader)
        return rows, reader.fieldnames


schema = load_schema("customers")

valid_source, valid_headers = read_csv("customers_valid.csv")
validate_headers(valid_headers, schema)
valid_rows, invalid_rows = validate_rows(valid_source, schema)
assert len(valid_rows) == 2
assert len(invalid_rows) == 0

invalid_source, invalid_headers = read_csv("customers_invalid.csv")
validate_headers(invalid_headers, schema)
valid_rows, invalid_rows = validate_rows(invalid_source, schema)
assert len(valid_rows) == 1
assert len(invalid_rows) == 3
assert any(
    error["code"] == "DUPLICATE_KEY"
    for item in invalid_rows
    for error in item["errors"]
)

print("Validator test passed: valid=2, invalid-case=3 quarantined")
