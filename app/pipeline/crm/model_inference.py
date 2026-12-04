"""Strict frozen V4 Random Forest inference: no fitting and no feature substitutes."""
from __future__ import annotations

from pathlib import Path
from typing import Union

import joblib
import numpy as np
import pandas as pd

from .pet_features import V4_FEATURES


class ModelArtifactError(RuntimeError):
    pass


def load_v4_model(path: Union[str, Path]) -> dict:
    artifact = joblib.load(path)
    required = {"model", "features", "threshold", "config"}
    if not isinstance(artifact, dict) or required.difference(artifact):
        raise ModelArtifactError("Saved V4 artifact is missing model, features, threshold or config.")
    if artifact["features"] != V4_FEATURES:
        raise ModelArtifactError("Saved V4 feature order differs from the validated V4 contract; refusing inference.")
    if not hasattr(artifact["model"], "predict_proba"):
        raise ModelArtifactError("Saved V4 artifact does not expose predict_proba.")
    if list(artifact["model"].classes_) != [0, 1]:
        raise ModelArtifactError("Expected binary classes [0, 1] for nonreturn probability.")
    return artifact


def score(eligible_features: pd.DataFrame, artifact: dict) -> pd.DataFrame:
    if eligible_features.empty:
        return eligible_features.assign(predicted_personalized_nonreturn_risk=pd.Series(dtype=float))
    features = artifact["features"]
    missing = set(features).difference(eligible_features.columns)
    if missing:
        raise ModelArtifactError(f"Cannot score: feature columns missing: {sorted(missing)}")
    values = eligible_features[features].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ModelArtifactError("Cannot score: non-finite pre-anchor feature values.")
    result = eligible_features.copy()
    result["predicted_personalized_nonreturn_risk"] = artifact["model"].predict_proba(result[features])[:, 1]
    result["model_name"] = "V4 frozen Random Forest"
    result["model_classification_threshold_validation_selected"] = float(artifact["threshold"])
    return result
