"""Local partition discovery and mocked Drive snapshot reads, without cloud I/O."""

import tempfile
import unittest
from pathlib import Path
from threading import Lock
from unittest.mock import Mock, patch

from app.storage import GoogleDriveZoneStorage, LocalZoneStorage, FOLDER_MIME


class StorageTests(unittest.TestCase):
    def test_local_partition_discovery_ignores_current_and_invalid_dates(self):
        with tempfile.TemporaryDirectory(prefix="wph-storage-tests-") as temp:
            store = LocalZoneStorage(Path(temp))
            for name in ("current", "load_date=2026-09-02", "load_date=2026-09-01", "load_date=2026-02-31"):
                (Path(temp) / name).mkdir()
            self.assertEqual(store.list_partitions(), ["2026-09-01", "2026-09-02"])

    def test_drive_children_follow_all_metadata_pages(self):
        store = GoogleDriveZoneStorage.__new__(GoogleDriveZoneStorage)
        service = Mock()
        service.files.return_value.list.return_value.execute.side_effect = [
            {"files":[{"id":"one","name":"one"}],"nextPageToken":"next"},
            {"files":[{"id":"two","name":"two"}]},
        ]
        self.assertEqual(len(store._children(service, "root")), 2)
        self.assertEqual(service.files.return_value.list.call_args.kwargs["pageToken"], "next")

    def test_duplicate_drive_partition_names_are_rejected(self):
        store = GoogleDriveZoneStorage.__new__(GoogleDriveZoneStorage)
        store.service, store.root_folder_id = Mock(), "root"
        store._children = Mock(return_value=[{"id":"one","name":"load_date=2026-09-01"},
                                           {"id":"two","name":"load_date=2026-09-01"}])
        with self.assertRaisesRegex(ValueError, "Duplicate Drive load-date folder"):
            store.list_partitions()

    def test_drive_snapshot_reads_requested_csvs_without_writes(self):
        store = GoogleDriveZoneStorage.__new__(GoogleDriveZoneStorage)
        store._credentials, store._lock = Mock(), Lock()
        store._partition_folders = {"2026-09-01":"folder"}
        store._partition_files = {"2026-09-01":{"branches.csv":{"id":"csv-id","mimeType":"text/csv"}}}
        service = Mock()
        service.files.return_value.get_media.return_value = "request"

        class Download:
            def __init__(self, output, request):
                output.write(b"branch_id,name\n1,Sample\n")
            def next_chunk(self):
                return None, True

        with patch("app.storage.build", return_value=service), patch("app.storage.MediaIoBaseDownload", Download):
            result = store.read_many(["load_date=2026-09-01/branches.csv"])
        self.assertIn("branch_id", result["load_date=2026-09-01/branches.csv"])
        service.files.return_value.create.assert_not_called()
        service.files.return_value.update.assert_not_called()
        service.files.return_value.delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
