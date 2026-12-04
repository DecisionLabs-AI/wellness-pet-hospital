"""Frozen DS handover policy; no training or scheduler is part of this DAG."""
from pathlib import Path

MODEL_ARTIFACT = Path(__file__).resolve().parents[3] / "models/random_forest_model.joblib"
HIGH_RISK_THRESHOLD = 0.6957092945101275
HIGH_VALUE_THRESHOLD = 13625.00
MINIMUM_PRIOR_GAPS = 4
IQR_SCALE = 1.349
POLICY_VERSION = "handover-v5-risk-value"
