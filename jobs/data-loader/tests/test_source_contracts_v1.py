"""Validate all original mock CSV files against Source Contract V1."""

import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


sys.path.insert(0, "/app")

from main import _write_core_parquet
from validator import load_schema, validate_headers, validate_rows


SOURCE_DIRECTORY = Path(os.environ.get("SOURCE_V1_DIR", "/source-v1"))
if not SOURCE_DIRECTORY.is_dir():
    raise RuntimeError(f"Source V1 directory not found: {SOURCE_DIRECTORY}")

schema_directory = Path("/app/schemas")
entities = sorted(path.stem for path in schema_directory.glob("*.json"))
assert len(entities) == 18


class FakeBlob:
    def __init__(self):
        self.payload = None

    def upload_from_string(self, payload, content_type):
        assert content_type == "application/vnd.apache.parquet"
        self.payload = payload


class FakeBucket:
    def __init__(self):
        self.blobs = {}

    def blob(self, object_name):
        self.blobs[object_name] = FakeBlob()
        return self.blobs[object_name]


bucket = FakeBucket()
total_records = 0
for entity in entities:
    source_path = SOURCE_DIRECTORY / f"{entity}.csv"
    assert source_path.is_file(), f"Missing source file: {source_path}"
    with source_path.open(encoding="utf-8-sig", newline="") as source_file:
        reader = csv.DictReader(source_file)
        rows = list(reader)
        headers = list(reader.fieldnames or [])

    schema = load_schema(entity)
    validate_headers(headers, schema)
    valid_rows, invalid_rows = validate_rows(rows, schema)
    assert not invalid_rows, f"{entity}: {invalid_rows[:3]}"
    assert len(valid_rows) == len(rows)
    enriched_rows = [
        {
            **row,
            "_batch_id": f"batch_{entity}",
            "_source_file": f"gs://test/{entity}.csv#1",
            "_source_generation": "1",
            "_processed_at": datetime(2026, 9, 13, tzinfo=timezone.utc),
            "_schema_version": "v1",
        }
        for row in valid_rows
    ]
    core_object = f"core/wellness_pet/load_date=2026-09-12/{entity}.parquet"
    written = _write_core_parquet(bucket, core_object, enriched_rows)
    assert written == len(rows)
    table = pq.read_table(pa.BufferReader(bucket.blobs[core_object].payload))
    assert table.num_rows == len(rows)
    assert table.column("_schema_version").to_pylist() == ["v1"] * len(rows)
    total_records += len(rows)

print(
    f"Source Contract V1 test passed: entities={len(entities)} "
    f"records={total_records} invalid=0 parquet=18"
)
