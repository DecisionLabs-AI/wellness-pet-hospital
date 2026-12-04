"""Model Health & Retraining Decision: V3.1 outcome labels, PSI, monthly baseline rule and the proposed decision policy."""

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app import model_health as mh
from app.pipeline.tasks.dwh_to_crm import digest

D = dt.date.fromisoformat


class OutcomeLabelTests(unittest.TestCase):
    def frame(self, *rows):
        return pd.DataFrame([{"pet_key": k, "last_qualifying_visit_date": last, "personalized_threshold_days": t,
                              "predicted_personalized_nonreturn_risk": r} for k, last, t, r in rows])

    def test_v31_rules_with_floor_equality_and_censoring(self):
        # last 2026-10-01, threshold 30.6 -> last normal day 2026-10-31, crossing 2026-11-01
        scores = self.frame((1, "2026-10-01", 30.6, .9), (2, "2026-10-01", 30.6, .2), (3, "2026-10-01", 30.6, .7),
                            (4, "2026-10-01", 30.6, .5), (5, "2026-10-01", 30.0, .4))
        returns = {1: D("2026-11-01"),   # returned ON the crossing day -> crossed first -> positive
                   2: D("2026-10-31"),   # returned on the last normal day (equality) -> negative
                   5: D("2026-10-31")}   # threshold exactly 30: day 30 is still normal -> negative
        labels, used, crossings, neg, pos, pending = mh.label_outcomes(scores, returns, D("2026-11-01"))
        # 1: returned on the crossing day -> positive; 2: equality -> negative; 3, 4: no return -> positive; 5: negative
        self.assertEqual((labels, neg, pos, pending), ([1, 0, 1, 1, 0], 2, 3, 0))
        self.assertEqual(crossings[0], D("2026-11-01"))
        # Before the crossing day with no return, a pet is censored (never labelled 0).
        labels, _, _, neg, pos, pending = mh.label_outcomes(scores.iloc[[2]], {}, D("2026-10-31"))
        self.assertEqual((labels, neg, pos, pending), ([], 0, 0, 1))

    def test_resolved_scores_follow_labels(self):
        scores = self.frame((1, "2026-10-01", 10, .8), (2, "2026-10-01", 10, .3))
        labels, used, _, _, _, _ = mh.label_outcomes(scores, {2: D("2026-10-05")}, D("2026-12-01"))
        self.assertEqual(list(zip(labels, used)), [(1, .8), (0, .3)])


class PsiAndPolicyTests(unittest.TestCase):
    def test_psi_zero_for_identical_and_large_for_shifted(self):
        same, _, _ = mh._psi([.1, .5, .9], [.1, .5, .9])
        self.assertAlmostEqual(same, 0.0)
        shifted, _, _ = mh._psi([.05] * 50 + [.95] * 50, [.95] * 100)
        self.assertGreater(shifted, mh.POLICY["psi_investigate"])

    def decide(self, perf, pred="NOT_EVALUATED", psi=None, data="INSUFFICIENT"):
        return mh.retraining_status({"status": "NOT_EVALUATED"}, {"status": pred, "psi": psi}, {"status": perf}, {"status": data})["status"]

    def test_decision_policy(self):
        self.assertEqual(self.decide("PENDING_OUTCOMES"), "INSUFFICIENT_EVIDENCE")
        self.assertEqual(self.decide("NOT_EVALUATED"), "INSUFFICIENT_EVIDENCE")
        self.assertEqual(self.decide("PENDING_OUTCOMES", "MONITOR", .15), "MONITOR")   # drift alone never asks for retraining
        self.assertEqual(self.decide("PENDING_OUTCOMES", "INVESTIGATE", .3), "MONITOR")
        self.assertEqual(self.decide("STABLE"), "HEALTHY")
        self.assertEqual(self.decide("MONITOR"), "MONITOR")
        self.assertEqual(self.decide("REVIEW"), "REVIEW_FOR_RETRAINING")


class PredictionDriftBaselineTests(unittest.TestCase):
    def snapshot(self, root, run_id, cutoff, risks, model="m1", tamper=False):
        folder = root / "runs" / run_id
        folder.mkdir(parents=True)
        pd.DataFrame({"pet_key": range(len(risks)), "predicted_personalized_nonreturn_risk": risks}).to_csv(folder / "crm_priority.csv", index=False)
        manifest = {"run_id": run_id, "status": "VERIFIED", "score_as_of_date": cutoff, "model_sha256": model, "branch_id": 1,
                    "verified_at": cutoff + "T00:00:00", "files": {"crm_priority.csv": "0" * 64 if tamper else digest(folder / "crm_priority.csv")}}
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return manifest

    def test_same_month_is_not_evaluated_later_month_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.snapshot(root, "bad", "2026-10-01", [.1] * 10, tamper=True)      # hash mismatch: never a baseline
            self.snapshot(root, "other_model", "2026-10-02", [.1] * 10, model="m2")
            self.snapshot(root, "base", "2026-11-09", [.2] * 10)
            same = self.snapshot(root, "same", "2026-11-10", [.2] * 10)
            result = mh.prediction_drift(root, same)
            self.assertEqual((result["status"], result["baseline"]["snapshot_id"], result["psi"]), ("NOT_EVALUATED", "base", None))
            later = self.snapshot(root, "later", "2026-12-10", [.9] * 10)
            result = mh.prediction_drift(root, later)
            self.assertEqual(result["baseline"]["snapshot_id"], "base")
            self.assertEqual(result["status"], "INVESTIGATE")
            self.assertGreater(result["psi"], 0.2)


if __name__ == "__main__":
    unittest.main()
