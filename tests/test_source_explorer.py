"""Read-only RAW/STG previews from local fixtures and a mocked Drive client."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import main, sql_explorer as explorer
from app.pipeline.registry import RAW_ENTITIES
from app.storage import LocalZoneStorage, GoogleDriveZoneStorage


class SourceExplorerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wph-source-explorer-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = LocalZoneStorage(self.root / "raw")
        self.stg = LocalZoneStorage(self.root / "stg")
        self.raw.write_text("load_date=2026-09-01/branches.csv", '\ufeffbranch_id,name\r\n1,"สาขา, กรุงเทพ"\r\n2,"Two\nlines"\r\n')
        self.raw.write_text("load_date=2026-09-02/branches.csv", "branch_id,name\n3,New\n")
        self.stg.write_text("load_date=2026-09-01/branches.csv", "branch_id,name,_batch_id\n1,STG,batch-1\n")
        context = patch.object(explorer, "storage_backend", side_effect=lambda zone: {"raw":self.raw,"stg":self.stg}[zone])
        context.start()
        self.addCleanup(context.stop)

    def test_dates_come_from_storage_and_catalog_marks_missing_without_loading(self):
        self.assertEqual(explorer.source_dates("raw")["load_dates"], ["2026-09-01","2026-09-02"])
        self.assertEqual(explorer.source_dates("stg")["load_dates"], ["2026-09-01"])
        catalog=explorer.source_catalog("raw","2026-09-01")
        self.assertEqual(len(catalog["tables"]),18)
        self.assertEqual([item["name"] for item in catalog["tables"]],list(RAW_ENTITIES))
        self.assertEqual(sum(item["available"] for item in catalog["tables"]),1)
        self.assertTrue(all(item["row_count"] is None for item in catalog["tables"]))
        self.assertEqual(catalog["backend"],"local")

    def test_preview_preserves_actual_csv_header_text_metadata_and_data_date(self):
        data=explorer.source_preview("raw","2026-09-01","branches")
        self.assertEqual(data["rows"],[["1","สาขา, กรุงเทพ"],["2","Two\nlines"]])
        self.assertEqual(data["total_rows"],2)
        self.assertEqual(data["column_info"][0]["type"],"CSV text")
        self.assertIsNone(data["column_info"][0]["nullable"])
        self.assertEqual(explorer.source_preview("raw","2026-09-02","branches")["rows"],[["3","New"]])
        self.assertEqual(explorer.source_preview("stg","2026-09-01","branches")["columns"], ["branch_id","name","_batch_id"])

    def test_preview_is_bounded_and_leaves_all_source_files_unchanged(self):
        self.raw.write_text("load_date=2026-09-01/customers.csv", "customer_id\n" + "\n".join(map(str,range(101))) + "\n")
        paths=[path for path in self.root.rglob("*") if path.is_file()]
        before={str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
        data=explorer.source_preview("raw","2026-09-01","customers")
        self.assertEqual((data["returned_rows"],data["total_rows"],data["truncated"]),(100,101,True))
        self.assertEqual(before,{str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})

    def test_invalid_zone_date_entity_missing_file_and_malformed_csv(self):
        for args in (("mart","2026-09-01","branches"),("raw","../etc","branches"),("raw","2026-02-30","branches"),("raw","2026-09-01","../../secrets")):
            with self.subTest(args=args),self.assertRaises(explorer.ExplorerError):
                explorer.source_preview(*args)
        with self.assertRaises(explorer.ExplorerError) as caught:
            explorer.source_preview("raw","2026-09-01","visits")
        self.assertEqual(caught.exception.status_code,404)
        self.raw.write_text("load_date=2026-09-01/visits.csv", "a,b\n1,2,3\n")
        with self.assertRaisesRegex(explorer.ExplorerError,"expected 2"):
            explorer.source_preview("raw","2026-09-01","visits")
        self.raw.write_text("load_date=2026-09-01/visits.csv", "")
        with self.assertRaisesRegex(explorer.ExplorerError,"no CSV header"):
            explorer.source_preview("raw","2026-09-01","visits")
        self.raw.write_text("load_date=2026-09-01/visits.csv", "visit_id\n")
        self.assertEqual(explorer.source_preview("raw","2026-09-01","visits")["total_rows"],0)
        with patch.object(explorer,"MAX_CSV_BYTES",1),self.assertRaises(explorer.ExplorerError) as caught:
            explorer.source_preview("raw","2026-09-01","branches")
        self.assertEqual(caught.exception.status_code,413)

    def test_symlink_cannot_preview_a_file_outside_the_configured_root(self):
        target=self.root/"private.csv"
        target.write_text("secret\nprivate\n")
        (self.raw.root/"load_date=2026-09-01/visits.csv").symlink_to(target)
        with self.assertRaises(explorer.ExplorerError):
            explorer.source_preview("raw","2026-09-01","visits")

    def test_drive_resolves_metadata_before_bounded_media_download_with_no_writes(self):
        store=GoogleDriveZoneStorage.__new__(GoogleDriveZoneStorage)
        store._partition_folders={"2026-09-01":"partition-id"}
        store.list_partitions=Mock(return_value=["2026-09-01"])
        store._children=Mock(return_value=[{"id":"file-id","name":"branches.csv","mimeType":"text/csv"}])
        store.service=Mock()
        store.service.files.return_value.get.return_value.execute.return_value={"id":"file-id","name":"branches.csv","mimeType":"text/csv","size":"20"}
        media=store.service.files.return_value.get_media.return_value
        media.headers={}
        media.execute.return_value=b"branch_id,name\n1,Drive\n"
        with patch.object(explorer,"storage_backend",return_value=store):
            data=main.sql_source_preview("raw","2026-09-01","branches")
        self.assertEqual(data["backend"],"google_drive")
        self.assertEqual(data["rows"],[["1","Drive"]])
        self.assertIn("Range",media.headers)
        store.service.files.return_value.get.assert_called_once()
        for method in ("create","update","delete"):
            getattr(store.service.files.return_value,method).assert_not_called()

    def test_storage_errors_do_not_expose_credentials_or_paths(self):
        with patch.object(explorer,"storage_backend",side_effect=ValueError("secret-value")):
            with self.assertRaises(explorer.ExplorerError) as caught:
                explorer.source_dates("raw")
        self.assertNotIn("secret-value",str(caught.exception))


if __name__ == "__main__":
    unittest.main()
