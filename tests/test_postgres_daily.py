"""Daily loads: only selected STG contents; untouched dates/keys survive."""
import tempfile
import unittest
from pathlib import Path

from app.storage import LocalZoneStorage
from app.pipeline.current_dwh import CurrentDwh
from app.pipeline.postgres_dwh import PostgresCurrentDwh
from app.pipeline.postgres_daily import merge_daily
from app.pipeline.tasks import raw_to_stg
from support import csv_text


class DailyTests(unittest.TestCase):
    def test_prepare_reads_only_selected_partition(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, stg = LocalZoneStorage(root / 'raw'), LocalZoneStorage(root / 'stg')
            raw.write_text('load_date=2026-11-08/branches.csv', csv_text('branches'))
            raw_to_stg.run('branches', '2026-11-08', 'fixture', raw, stg)
            stg.write_text('load_date=2026-11-07/branches.csv', 'INVALID HISTORICAL FILE MUST NOT BE READ')
            original, requested = stg.read_many, []
            def read(paths):
                requested.extend(paths)
                self.assertTrue(all('2026-11-08/' in p for p in paths))
                return original(paths)
            stg.read_many = read
            context = object.__new__(PostgresCurrentDwh)
            CurrentDwh.__init__(context, stg, None, '2026-11-08')
            result = context.prepare('dim_branch')
            self.assertEqual(requested, ['load_date=2026-11-08/branches.csv'])
            self.assertEqual(result['source_dates'], ['2026-11-08'])
            self.assertEqual(result['load_strategy'], 'daily_keyed_upsert')

    def test_older_master_cannot_overwrite_newer_master(self):
        from test_postgres_dwh import verified_fixture
        from app.pipeline.postgres_migration import sqlite_proposals
        with tempfile.TemporaryDirectory() as directory:
            store = verified_fixture(Path(directory))
            with sqlite_proposals(store.path) as proposals:
                old = proposals['dim_branch']['rows']
                changed = [{**old[0], 'branch_name': 'OLDER'}]
                merged, written, dates, ignored = merge_daily('dim_branch', old, changed,
                    {'as_of_date':'2026-11-09'}, {}, '2026-11-08')
                self.assertEqual(merged[0]['branch_name'], old[0]['branch_name'])
                self.assertEqual(written, [])
                self.assertEqual(ignored, 1)

