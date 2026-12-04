import unittest

from app.observability import volume_signal


class VolumeSignalTests(unittest.TestCase):
    def test_requires_seven_previous_dates(self):
        self.assertEqual(volume_signal([{"source_rows": 100}] * 7)["status"], "INSUFFICIENT_HISTORY")

    def test_baseline_excludes_current_observation(self):
        history = [{"source_rows": 100}] * 14
        latest = {"source_rows": 130, "run_id": "new", "load_date": "2026-11-09"}
        signal = volume_signal(history + [latest])
        self.assertEqual(signal["baseline_median"], 100)
        self.assertEqual(signal["relative_change"], .30)
        self.assertEqual(signal["status"], "ALERT")
        self.assertEqual(volume_signal(history + [{**latest, "source_rows": 129}])["status"], "NORMAL")
