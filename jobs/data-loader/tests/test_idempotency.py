"""Repeatable checks for source-generation idempotency."""

import sys
from pathlib import Path

from google.api_core.exceptions import Conflict


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import _build_idempotency_ids, _load_bigquery


source_v1 = "gs://wellness-pet-data-dev/raw/customers.csv#1001"
source_v2 = "gs://wellness-pet-data-dev/raw/customers.csv#1002"

batch_v1, job_v1 = _build_idempotency_ids("customers", source_v1)
assert (batch_v1, job_v1) == _build_idempotency_ids("customers", source_v1)
assert (batch_v1, job_v1) != _build_idempotency_ids("customers", source_v2)


class FakeJob:
    output_rows = 2

    def result(self):
        return self


class ExistingJobClient:
    def __init__(self):
        self.existing_job = FakeJob()
        self.requested_job_id = None

    def load_table_from_json(self, *args, **kwargs):
        self.requested_job_id = kwargs["job_id"]
        raise Conflict("job already exists")

    def get_job(self, job_id, location):
        assert job_id == self.requested_job_id
        assert location == "asia-southeast3"
        return self.existing_job


client = ExistingJobClient()
loaded = _load_bigquery(
    client=client,
    target_table="gcp-dp-core.raw_wph.customers",
    rows=[{"customer_id": 1}, {"customer_id": 2}],
    job_id=job_v1,
    location="asia-southeast3",
)
assert loaded == 2

print("Idempotency test passed: stable IDs and existing load job reuse")
