"""ML observability reads only real model files and hash-verified snapshots (temporary fixtures)."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import ml_observability as ml
from app.config import settings
from app.pipeline.tasks.dwh_to_crm import CrmRunContext, TASKS
from test_crm_pipeline import fixture_warehouse


class MlObservabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-ml-obs-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for patcher in (patch.object(settings, "dwh_destination", "sqlite"), patch.object(settings, "data_dir", self.root)):
            patcher.start()
            self.addCleanup(patcher.stop)
        _, self.as_of = fixture_warehouse(self.root)

    def snapshot(self, run_id):
        context = CrmRunContext(run_id, self.as_of)
        for task in TASKS:
            context.execute(task)
        return context

    def test_model_metrics_are_the_saved_evaluation_of_this_artifact(self):
        model = ml.model_evidence()
        self.assertEqual(model["model_version"], "Random Forest V4")
        self.assertEqual([h["split"] for h in model["holdout"]], ["test", "validation"])
        test = model["holdout"][0]
        self.assertEqual((test["observations"], test["positives"]), (1417, 762))
        for key in ("pr_auc", "precision", "recall", "f1"):
            self.assertTrue(0 < test[key] < 1)
        self.assertTrue(model["holdout_matches_artifact"])
        self.assertEqual(len(model["artifact_sha256"]), 64)

    def test_holdout_is_not_claimed_when_saved_evaluation_differs_or_is_missing(self):
        with patch.object(ml, "MODEL_COMPARISON", self.root / "missing.csv"):
            model = ml.model_evidence()
        self.assertEqual(model["holdout"], [])
        self.assertFalse(model["holdout_matches_artifact"])
        altered = self.root / "altered.csv"
        with ml.MODEL_COMPARISON.open(newline="") as source:
            records = list(csv.DictReader(source))
        for record in records:
            record["threshold"] = "0.5"
        with altered.open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
        with patch.object(ml, "MODEL_COMPARISON", altered):
            self.assertFalse(ml.model_evidence()["holdout_matches_artifact"])

    def test_active_snapshot_reports_current_scoring_separately_with_validation(self):
        context = self.snapshot("snap_a")
        active = ml.active_snapshot(context.root)
        self.assertEqual((active["status"], active["snapshot_id"]), ("VERIFIED", "snap_a"))
        self.assertEqual((active["score_as_of_date"], active["score_month"]), (self.as_of, self.as_of[:7]))
        self.assertTrue(active["validation"])
        self.assertTrue(all(check["status"] == "PASSED" for check in active["validation"]), active["validation"])
        quality = active["feature_quality"]
        self.assertEqual((quality["features_present"], quality["missing_cells"], quality["non_finite_cells"]), (20, 0, 0))
        cohort = active["distribution"]["cohorts"]["sukhumvit"]
        self.assertEqual(sum(cohort["priority_counts"].values()), cohort["pets"])
        self.assertEqual(sum(cohort["histogram"]), cohort["pets"])
        self.assertEqual(cohort["pets"], active["counts"]["dashboard_pets"])
        self.assertIn("no current performance claim", active["current_model_performance"])
        cohort_quality = active["cohort_feature_quality"]  # Sukhumvit cohort only
        self.assertEqual(cohort_quality["pets"], cohort["pets"])
        self.assertEqual((cohort_quality["features_present"], cohort_quality["completeness"]), (20, 1.0))

    def test_tampered_snapshot_is_reported_unverified_not_shown_as_current(self):
        context = self.snapshot("snap_a")
        with (context.path / "pet_single_view.csv").open("a") as source:
            source.write("tampered")
        active = ml.active_snapshot(context.root)
        self.assertEqual(active["status"], "UNVERIFIED")
        self.assertNotIn("validation", active)

    def test_no_snapshot_is_explicit(self):
        self.assertEqual(ml.active_snapshot(self.root / "crm")["status"], "NO_SNAPSHOT")

    def test_history_keeps_every_snapshot_with_one_active_and_ignores_unverified_runs(self):
        self.snapshot("snap_a")
        second = self.snapshot("snap_b")
        (second.root / "runs" / "incomplete").mkdir()  # run without a manifest is not history
        history = ml.scoring_history(second.root, "snap_a")
        self.assertEqual(sorted(item["snapshot_id"] for item in history), ["snap_a", "snap_b"])
        self.assertEqual({item["score_month"] for item in history}, {self.as_of[:7]})
        self.assertEqual([item["snapshot_id"] for item in history if item["active"]], ["snap_a"])
        self.assertTrue(all(item["files_intact"] for item in history))
        for item in history:  # per-snapshot Sukhumvit cohort, not the full scored batch
            self.assertEqual(item["sukhumvit"]["pets"], item["dashboard_pets"])
            self.assertEqual(sum(item["sukhumvit"]["priority_counts"].values()), item["dashboard_pets"])
        manifest = second.path / "manifest.json"
        data = json.loads(manifest.read_text())
        data["status"] = "FAILED"
        manifest.write_text(json.dumps(data))
        self.assertEqual([item["snapshot_id"] for item in ml.scoring_history(second.root, None)], ["snap_a"])


if __name__ == "__main__":
    unittest.main()
