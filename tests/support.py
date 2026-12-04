"""Small synthetic fixtures shared by isolated tests, not production mock data."""

import csv
import io

from app.pipeline.schema import entity_schema


def valid_row(entity):
    result = {}
    for name, rules in entity_schema(entity)["columns"].items():
        kind = rules["type"]
        if rules.get("allowed_values"):
            value = str(rules["allowed_values"][0])
        elif kind == "integer":
            value = "1"
        elif kind == "decimal":
            value = "10.00"
        elif kind == "boolean":
            value = "true"
        elif kind == "date":
            value = "2026-11-08"
        elif kind == "timestamp":
            value = "2026-11-08T09:00:00+07:00"
        elif name == "country_code":
            value = "TH"
        else:
            value = "sample"
        result[name] = value
    return result


def csv_text(entity, records=None):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(entity_schema(entity)["columns"]))
    writer.writeheader()
    writer.writerows([valid_row(entity)] if records is None else records)
    return output.getvalue()
