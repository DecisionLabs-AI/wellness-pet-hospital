"""Local temporary files only: whole-file validation, metadata and safe replacement."""

import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.pipeline.tasks import raw_to_stg
from app.storage import LocalZoneStorage
from support import csv_text, valid_row


class RawToStgTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wph-raw-tests-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.raw = LocalZoneStorage(root / "raw")
        self.stg = LocalZoneStorage(root / "stg")
        self.path = "load_date=2026-11-08/species.csv"

    def write_source(self, rows=None):
        return self.raw.write_text(self.path, csv_text("species", rows))

    def execute(self, **kwargs):
        return raw_to_stg.run("species", "2026-11-08", "test-batch", self.raw, self.stg, **kwargs)

    def test_preflight_missing_and_empty_sources(self):
        metadata, issues = raw_to_stg.preflight(["species"], "2026-11-08", self.raw)
        self.assertFalse(metadata)
        self.assertIn("species", issues)
        self.write_source([])
        _, issues = raw_to_stg.preflight(["species"], "2026-11-08", self.raw)
        self.assertIn("Header-only or empty", issues["species"])

    def test_success_metadata_and_reconciliation(self):
        self.write_source()
        result = self.execute()
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual(result["source_rows"], result["loaded_rows"] + result["rejected_rows"])
        record = next(csv.DictReader(io.StringIO(self.stg.read_text(self.path))))
        self.assertEqual(record["_batch_id"], "test-batch")
        self.assertEqual(record["_load_date"], "2026-11-08")
        self.assertEqual(record["_source_file"], "species.csv")
        self.assertEqual(record["_schema_version"], "v1")
        self.assertEqual(len(record["_row_hash"]), 64)
        self.assertTrue(record["_ingested_at"])

    def test_one_invalid_row_rejects_file_without_any_stg_write(self):
        good = valid_row("species")
        bad = {**good, "species_id": "2", "name": ""}
        self.write_source([good, bad])
        with (
            patch.object(self.stg, "write_text", wraps=self.stg.write_text) as write,
            patch.object(self.stg, "delete") as delete,
        ):
            result = self.execute()
        write.assert_not_called()
        delete.assert_not_called()
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(
            (result["source_rows"], result["loaded_rows"], result["rejected_rows"]), (2, 0, 2)
        )
        self.assertIsNone(result["quarantine_path"])
        self.assertIsNone(result["target_path"])
        self.assertIn("1 invalid row(s) out of 2", result["message"])
        self.assertIn("Row 3 | column name | REQUIRED", result["message"])
        self.assertFalse(self.stg.exists(self.path))

    def test_failed_file_preserves_previous_stg_then_corrected_file_replaces_it(self):
        good = valid_row("species")
        self.stg.write_text(self.path, "previous verified output\n")
        self.write_source([good, {**good, "species_id": "2", "name": ""}])
        first = self.execute()
        self.assertEqual(first["status"], "FAILED")
        self.assertEqual(self.stg.read_text(self.path), "previous verified output\n")
        self.write_source([{**good, "name": "Corrected"}])
        second = self.execute()
        self.assertEqual(second["status"], "SUCCESS")
        self.assertIsNone(second["quarantine_path"])
        output = list(csv.DictReader(io.StringIO(self.stg.read_text(self.path))))
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["name"], "Corrected")

    def test_legacy_quarantine_is_not_created_changed_or_deleted(self):
        legacy_path = "load_date=2026-11-08/_quarantine/species.csv"
        self.stg.write_text(legacy_path, "historical audit data\n")
        self.write_source()
        self.assertEqual(self.execute()["status"], "SUCCESS")
        self.assertEqual(self.stg.read_text(legacy_path), "historical audit data\n")

    def test_validation_log_lists_columns_without_source_cell_values(self):
        good = valid_row("species")
        self.write_source([good, {**good, "species_id": "2", "is_active": "private-invalid-value"}])
        result = self.execute()
        self.assertIn("Row 3 | column is_active | INVALID_BOOLEAN", result["message"])
        self.assertNotIn("private-invalid-value", result["message"])

    def test_preflight_snapshot_is_the_content_that_gets_loaded(self):
        self.write_source()
        metadata, issues = raw_to_stg.preflight(["species"], "2026-11-08", self.raw)
        self.assertEqual(issues, {})
        self.raw.write_text(self.path, "invalid,changed,header\n1,2,3\n")
        result = self.execute(
            source_text=metadata["species"]["text"], source_path=metadata["species"]["source_path"]
        )
        self.assertEqual(result["status"], "SUCCESS")


if __name__ == "__main__":
    unittest.main()
