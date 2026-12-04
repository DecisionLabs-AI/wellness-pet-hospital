import unittest

from app.management import verified_coverage
from app.pipeline.registry import MART_TASKS


def reports(**overrides):
    base = {table: {"reconciliation_status": "PASSED", "as_of_date": "2026-11-25"} for table in MART_TASKS}
    base.update(overrides)
    return base


class VerifiedCoverageTest(unittest.TestCase):
    def test_all_tables_verified_gives_their_cutoff(self):
        self.assertEqual(verified_coverage(reports()), "2026-11-25")

    def test_earliest_verified_cutoff_wins(self):
        table = MART_TASKS[0]
        self.assertEqual(verified_coverage(reports(**{table: {"reconciliation_status": "PASSED", "as_of_date": "2026-11-24"}})), "2026-11-24")

    def test_missing_or_unverified_table_gives_no_date(self):
        table = MART_TASKS[-1]
        self.assertIsNone(verified_coverage(reports(**{table: {"reconciliation_status": "FAILED", "as_of_date": "2026-11-25"}})))
        trimmed = reports(); trimmed.pop(table)
        self.assertIsNone(verified_coverage(trimmed))
        self.assertIsNone(verified_coverage({}))


if __name__ == "__main__":
    unittest.main()
