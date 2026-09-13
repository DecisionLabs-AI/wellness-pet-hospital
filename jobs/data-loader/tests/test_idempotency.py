"""Repeatable checks for raw-to-core idempotency and Parquet output."""

import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


sys.path.insert(
    0,
    "/app" if Path("/app/main.py").is_file() else str(Path(__file__).resolve().parents[1]),
)

from main import _build_batch_id, _should_skip_source, _write_core_parquet


source_v1 = "gs://wellness-pet-data-dev/raw/customers.csv#1001"
source_v2 = "gs://wellness-pet-data-dev/raw/customers.csv#1002"

batch_v1 = _build_batch_id("raw_to_core_v1", "customers", source_v1)
assert batch_v1 == _build_batch_id("raw_to_core_v1", "customers", source_v1)
assert batch_v1 != _build_batch_id("raw_to_core_v1", "customers", source_v2)
assert batch_v1 != _build_batch_id("another-stage", "customers", source_v1)

assert _should_skip_source(already_processed=True, core_exists=True)
assert not _should_skip_source(already_processed=True, core_exists=False)
assert not _should_skip_source(already_processed=False, core_exists=True)
assert not _should_skip_source(already_processed=False, core_exists=False)


class FakeBlob:
    def __init__(self):
        self.payload = None
        self.content_type = None

    def upload_from_string(self, payload, content_type):
        self.payload = payload
        self.content_type = content_type


class FakeBucket:
    def __init__(self):
        self.output_blob = FakeBlob()

    def blob(self, object_name):
        assert object_name.endswith("customers.parquet")
        return self.output_blob


bucket = FakeBucket()
written = _write_core_parquet(
    bucket=bucket,
    core_object="core/wellness_pet/load_date=2026-09-12/customers.parquet",
    rows=[{"customer_id": 1}, {"customer_id": 2}],
)
assert written == 2
assert bucket.output_blob.content_type == "application/vnd.apache.parquet"
table = pq.read_table(pa.BufferReader(bucket.output_blob.payload))
assert table.column("customer_id").to_pylist() == [1, 2]

print(
    "Idempotency test passed: stable IDs, missing-output repair, "
    "and typed Parquet output"
)
