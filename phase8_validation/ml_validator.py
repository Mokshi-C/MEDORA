"""Phase 8 Section 4: ML Model Validation (strictly read-only on Phase 1-2 artifacts).

Recomputes actual MAE, RMSE, R², and baseline comparison metrics from the saved
test-set prediction CSVs, verifies exact 35-feature ordering and model loading,
checks prediction stability and invalid/NaN values, and explicitly marks all
metrics as synthetic-data results (never claiming real-world predictive accuracy).
"""
from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from hospital_intelligence_agent.config import (
    DEFAULT_DATASETS_DIR,
    DEFAULT_MODELS_DIR,
    EXPECTED_FEATURES,
    EXPECTED_HOSPITAL_COUNT,
)
from hospital_intelligence_agent.data_loader import load_datasets, slice_as_of
from hospital_intelligence_agent.feature_builder import build_inference_features
from hospital_intelligence_agent.model_registry import ModelRegistry

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PREDICTIONS_DIR = PROJECT_ROOT / "mediflow_output" / "predictions"
REPORTS_DIR = PROJECT_ROOT / "mediflow_output" / "reports"

_PRED_FILES = {
    "general_beds": "general_beds_predictions.csv",
    "icu_beds": "icu_beds_predictions.csv",
    "emergency_demand": "emergency_demand_predictions.csv",
}


def _regression_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    diff = y_true - y_pred
    mae = float(np.mean(np.abs(diff)))
    rmse = float(math.sqrt(np.mean(diff ** 2)))
    ss_res = float(np.sum(diff ** 2))
    ss_tot = float(np.sum((y_true - np.mean(y_true)) ** 2))
    r2 = float(1.0 - ss_res / ss_tot) if ss_tot > 0 else 0.0
    return {"mae": round(mae, 6), "rmse": round(rmse, 6), "r2": round(r2, 6)}


def validate_ml_models(
    datasets_dir: Path = DEFAULT_DATASETS_DIR,
    models_dir: Path = DEFAULT_MODELS_DIR,
    predictions_dir: Path = PREDICTIONS_DIR,
    as_of_timestamp_utc: str = "2025-06-29T20:00:00Z",
) -> Dict[str, Any]:
    """Validate all three Phase 2 XGBoost pipelines and test-set prediction CSVs."""
    warnings_captured: List[str] = []
    report: Dict[str, Any] = {
        "synthetic_only": True,
        "real_world_accuracy_claimed": False,
        "forecast_used_as_confirmed_capacity": False,
        "disclaimer": (
            "All metrics are computed strictly on synthetic demonstration data "
            "(180-day simulated dataset, 50 hospitals) and do NOT represent real-world "
            "clinical or hospital forecasting accuracy."
        ),
        "targets": {},
        "live_inference_check": {},
        "serialization_warnings": warnings_captured,
    }

    # 1. Recompute exact metrics on saved prediction CSVs
    for key, fname in _PRED_FILES.items():
        csv_path = predictions_dir / fname
        df = pd.read_csv(csv_path)
        null_counts = {col: int(df[col].isna().sum()) for col in ("actual", "predicted", "baseline_predicted")}
        y_true = df["actual"].to_numpy(dtype=float)
        y_pred = df["predicted"].to_numpy(dtype=float)
        y_base = df["baseline_predicted"].to_numpy(dtype=float)

        model_m = _regression_metrics(y_true, y_pred)
        base_m = _regression_metrics(y_true, y_base)
        n_hosp = int(df["hospital_id"].nunique())
        has_inf = bool(np.isinf(y_pred).any() or np.isinf(y_true).any())
        neg_preds = int(np.sum(y_pred < 0.0))

        report["targets"][key] = {
            "rows": int(len(df)),
            "hospitals_covered": n_hosp,
            "all_50_hospitals_covered": (n_hosp == EXPECTED_HOSPITAL_COUNT),
            "null_counts": null_counts,
            "has_inf": has_inf,
            "negative_prediction_count": neg_preds,
            "all_synthetic_flagged": bool(df["is_synthetic"].all()),
            "model_metrics": model_m,
            "baseline_metrics": base_m,
            "beats_baseline_mae": (model_m["mae"] < base_m["mae"]),
            "beats_baseline_rmse": (model_m["rmse"] < base_m["rmse"]),
            "mae_improvement_pct": round((base_m["mae"] - model_m["mae"]) / base_m["mae"] * 100.0, 3)
            if base_m["mae"] > 0
            else 0.0,
        }

    # 2. Load models, verify exact 35 features, test determinism/stability
    with warnings.catch_warnings(record=True) as w_list:
        warnings.simplefilter("always")
        registry = ModelRegistry(models_dir)
        datasets = load_datasets(datasets_dir)
        cutoff = slice_as_of(datasets, as_of_timestamp_utc=as_of_timestamp_utc)
        feats = build_inference_features(cutoff)
        feature_cols = list(feats.columns)
        exact_35 = (feature_cols == list(EXPECTED_FEATURES))
        feat_nulls = int(feats.isna().sum().sum())

        preds1 = registry.predict_all(feats)
        preds2 = registry.predict_all(feats)
        stable = bool(
            np.allclose(preds1.general_beds_raw, preds2.general_beds_raw, atol=0.0)
            and np.allclose(preds1.icu_beds_raw, preds2.icu_beds_raw, atol=0.0)
            and np.allclose(preds1.emergency_demand_raw, preds2.emergency_demand_raw, atol=0.0)
        )
        all_finite = bool(
            np.all(np.isfinite(preds1.general_beds_raw))
            and np.all(np.isfinite(preds1.icu_beds_raw))
            and np.all(np.isfinite(preds1.emergency_demand_raw))
        )

    for w in w_list:
        msg = f"{w.category.__name__}: {w.message}"
        if msg not in warnings_captured:
            warnings_captured.append(msg)

    report["live_inference_check"] = {
        "as_of_timestamp_utc": as_of_timestamp_utc,
        "feature_count": len(feature_cols),
        "exact_35_features_ordered": exact_35,
        "feature_null_count": feat_nulls,
        "prediction_hospital_count": len(preds1.hospital_ids),
        "deterministic_repeated_predictions": stable,
        "all_predictions_finite": all_finite,
        "models_loaded": [m.model_dump(mode="json") for m in registry.metadata],
    }

    return report


def save_validation_report(report: Dict[str, Any], output_path: Path) -> Path:
    target = Path(output_path).resolve()
    if "mediflow_output" in {p.lower() for p in target.parts}:
        raise ValueError(f"Refusing to write validation output inside mediflow_output/: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return target


if __name__ == "__main__":
    out = PROJECT_ROOT / "phase8_output" / "ml_validation_report.json"
    res = validate_ml_models()
    save_validation_report(res, out)
    print(f"ML validation report written to: {out}")
    print(json.dumps(res, indent=2))
