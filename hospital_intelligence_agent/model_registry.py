"""Read-only loader and batch inference wrapper for the 3 saved XGBoost pipelines."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

import joblib
import numpy as np
import pandas as pd

from .config import (
    DEFAULT_MODELS_DIR,
    EXPECTED_FEATURES,
    MODEL_EXPECTED_TARGETS,
    MODEL_FILENAMES,
)
from .schemas import ModelArtifactMetadata


class ModelArtifactError(RuntimeError):
    """Raised when a saved XGBoost artifact is missing, corrupt, or incompatible."""


@dataclass(frozen=True)
class ModelPredictions:
    hospital_ids: List[str]
    general_beds_raw: np.ndarray
    icu_beds_raw: np.ndarray
    emergency_demand_raw: np.ndarray


class ModelRegistry:
    """Loads all three Phase 2 Joblib artifacts once, strictly without retraining."""

    def __init__(self, models_dir: Path = DEFAULT_MODELS_DIR) -> None:
        self.models_dir = models_dir
        self._pipelines: Dict[str, object] = {}
        self._metadata: List[ModelArtifactMetadata] = []
        self._load_all()

    @property
    def metadata(self) -> List[ModelArtifactMetadata]:
        return list(self._metadata)

    def _load_all(self) -> None:
        for model_name, filename in MODEL_FILENAMES.items():
            path = self.models_dir / filename
            if not path.is_file():
                raise ModelArtifactError(f"Model artifact missing: {path}")
            artifact = joblib.load(path)
            if not isinstance(artifact, dict):
                raise ModelArtifactError(f"Unexpected artifact format in {path}: expected dict.")
            for key in ("pipeline", "features", "target", "test_cutoff_utc", "synthetic_only", "selected_hyperparameters"):
                if key not in artifact:
                    raise ModelArtifactError(f"Model artifact {path} missing required key '{key}'.")
            if artifact["features"] != EXPECTED_FEATURES:
                raise ModelArtifactError(
                    f"Feature mismatch in {model_name}: artifact expects {len(artifact['features'])} "
                    f"features differing from Phase 2 EXPECTED_FEATURES."
                )
            if artifact["target"] != MODEL_EXPECTED_TARGETS[model_name]:
                raise ModelArtifactError(
                    f"Target mismatch in {model_name}: expected {MODEL_EXPECTED_TARGETS[model_name]}, "
                    f"got {artifact['target']}."
                )
            if artifact["synthetic_only"] is not True:
                raise ModelArtifactError(f"Model artifact {model_name} must have synthetic_only=True.")
            pipeline = artifact["pipeline"]
            if not hasattr(pipeline, "predict"):
                raise ModelArtifactError(f"Model artifact {model_name} pipeline has no predict() method.")

            self._pipelines[model_name] = pipeline
            self._metadata.append(
                ModelArtifactMetadata(
                    model_name=model_name,
                    target_column=str(artifact["target"]),
                    artifact_path=str(path),
                    test_cutoff_utc=str(artifact["test_cutoff_utc"]),
                    feature_count=len(artifact["features"]),
                    synthetic_only=True,
                    selected_hyperparameters=dict(artifact["selected_hyperparameters"]),
                )
            )

    def predict_all(self, features_df: pd.DataFrame) -> ModelPredictions:
        """Run inference on all three loaded models without retraining or mutating state."""
        if list(features_df.columns) != EXPECTED_FEATURES:
            raise ModelArtifactError(
                "Input feature DataFrame columns/order do not exactly match the 35 training features."
            )
        if features_df.isna().any().any():
            raise ModelArtifactError("Input feature DataFrame contains NaN values.")

        results: Dict[str, np.ndarray] = {}
        for model_name in ("general_beds", "icu_beds", "emergency_demand"):
            preds = np.asarray(self._pipelines[model_name].predict(features_df), dtype=float)
            if preds.shape != (len(features_df),):
                raise ModelArtifactError(
                    f"Unexpected prediction shape for {model_name}: {preds.shape}"
                )
            if not np.isfinite(preds).all():
                raise ModelArtifactError(f"Non-finite predictions produced by {model_name}.")
            # Physical counts cannot be negative.
            results[model_name] = np.maximum(0.0, preds)

        return ModelPredictions(
            hospital_ids=features_df["hospital_id"].astype(str).tolist(),
            general_beds_raw=results["general_beds"],
            icu_beds_raw=results["icu_beds"],
            emergency_demand_raw=results["emergency_demand"],
        )
