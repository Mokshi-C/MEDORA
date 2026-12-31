"""Independent Emergency Demand V2 prediction service (exact 42-feature pipeline).

Strictly separate from the original 35-feature ``ModelRegistry`` / ``feature_builder.py``
so ``general_beds`` and ``icu_beds`` (and ``emergency_demand`` V1) remain untouched.
All trend features are strictly backward-looking (``timestamp <= as_of_timestamp_utc``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import pandas as pd

from hospital_intelligence_agent.config import (
    CATEGORICAL_FEATURES,
    EXPECTED_HOSPITAL_IDS,
    NUMERIC_FEATURES,
)
from hospital_intelligence_agent.data_loader import (
    DataIntegrityError,
    LoadedDatasets,
    parse_utc_timestamp,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CANDIDATE_MODELS_DIR = PROJECT_ROOT / "mediflow_output" / "models_v2_candidate"
DEMAND_V2_FILENAME = "emergency_demand_poisson_trend_v2.joblib"
MIN_TREND_HISTORY_HOURS = 336  # 14 days for er_roll_14d & er_same_hour_7d_ago (168h)

DEMAND_V2_EXTRA_NUMERIC: List[str] = [
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "er_roll_7d",
    "er_roll_14d",
    "er_same_hour_7d_ago",
]
DEMAND_V2_EXPECTED_FEATURES: List[str] = (
    list(CATEGORICAL_FEATURES) + list(NUMERIC_FEATURES) + DEMAND_V2_EXTRA_NUMERIC
)


def build_demand_v2_features(
    datasets: LoadedDatasets,
    as_of_timestamp_utc: str | datetime | pd.Timestamp | None = None,
) -> tuple[pd.DataFrame, pd.Timestamp]:
    """Build the exact 42-column cutoff-safe feature matrix strictly at ``<= as_of``."""
    as_of = parse_utc_timestamp(as_of_timestamp_utc, datasets.max_timestamp_utc)
    min_required = datasets.min_timestamp_utc + pd.Timedelta(hours=168)
    if as_of < min_required:
        raise ValueError(
            f"Timestamp {as_of} lacks the 168h (7d) history required for Emergency Demand V2 "
            f"(earliest supported origin: {min_required})."
        )

    window_start = as_of - pd.Timedelta(hours=MIN_TREND_HISTORY_HOURS)
    # Anti-leakage cutoff: discard ALL rows strictly after as_of.
    beds_win = datasets.beds.loc[
        (datasets.beds["timestamp"] >= window_start) & (datasets.beds["timestamp"] <= as_of)
    ].copy()
    demand_win = datasets.demand.loc[
        (datasets.demand["timestamp"] >= window_start) & (datasets.demand["timestamp"] <= as_of)
    ].copy()

    if beds_win["timestamp"].max() > as_of or demand_win["timestamp"].max() > as_of:
        raise DataIntegrityError(f"Future-data leakage detected after {as_of}.")

    merged = beds_win.merge(
        demand_win,
        on=["hospital_id", "timestamp", "day_of_week", "hour", "is_weekend", "is_synthetic"],
        how="inner",
        validate="one_to_one",
    ).sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)

    merged["hour"] = merged["timestamp"].dt.hour.astype(int)
    merged["day_of_week"] = merged["timestamp"].dt.day_of_week.astype(int)
    merged["is_weekend"] = (merged["day_of_week"] >= 5).astype(int)

    grouped = merged.groupby("hospital_id", sort=False)
    for col, prefix in [("occupied_general_beds", "gen"), ("occupied_icu_beds", "icu")]:
        for lag in (1, 3, 24):
            merged[f"{prefix}_occ_lag{lag}"] = grouped[col].shift(lag)
        merged[f"{prefix}_occ_roll6_including_t"] = grouped[col].transform(
            lambda s: s.rolling(6, min_periods=6).mean()
        )
        merged[f"{prefix}_occ_roll24_including_t"] = grouped[col].transform(
            lambda s: s.rolling(24, min_periods=24).mean()
        )

    # Strictly backward-looking cyclical + trend features (timestamp <= t only).
    merged["hour_sin"] = np.sin(2.0 * np.pi * merged["hour"] / 24.0)
    merged["hour_cos"] = np.cos(2.0 * np.pi * merged["hour"] / 24.0)
    merged["dow_sin"] = np.sin(2.0 * np.pi * merged["day_of_week"] / 7.0)
    merged["dow_cos"] = np.cos(2.0 * np.pi * merged["day_of_week"] / 7.0)
    merged["er_roll_7d"] = grouped["emergency_arrivals"].transform(
        lambda s: s.rolling(168, min_periods=24).mean()
    )
    merged["er_roll_14d"] = grouped["emergency_arrivals"].transform(
        lambda s: s.rolling(336, min_periods=24).mean()
    )
    merged["er_same_hour_7d_ago"] = grouped["emergency_arrivals"].shift(168)

    at_origin = (
        merged.loc[merged["timestamp"] == as_of]
        .sort_values("hospital_id")
        .reset_index(drop=True)
    )
    if set(at_origin["hospital_id"]) != set(EXPECTED_HOSPITAL_IDS):
        missing = sorted(set(EXPECTED_HOSPITAL_IDS) - set(at_origin["hospital_id"]))
        raise DataIntegrityError(f"Demand V2 feature matrix missing hospitals at {as_of}: {missing[:10]}")

    features_df = at_origin[DEMAND_V2_EXPECTED_FEATURES].copy()
    if list(features_df.columns) != DEMAND_V2_EXPECTED_FEATURES:
        raise DataIntegrityError("Demand V2 feature ordering mismatch.")
    if features_df.isna().any().any():
        bad = [c for c in DEMAND_V2_EXPECTED_FEATURES if features_df[c].isna().any()]
        raise DataIntegrityError(f"NaN values in Demand V2 features at {as_of}: {bad}")

    return features_df, as_of


class EmergencyDemandV2Service:
    """Thread-safe loader and inference wrapper for the 42-feature V2 candidate."""

    def __init__(self, models_dir: Path = CANDIDATE_MODELS_DIR) -> None:
        self._lock = threading.Lock()
        self.model_path = Path(models_dir) / DEMAND_V2_FILENAME
        self._artifact: Optional[Dict[str, Any]] = None
        self._load_error: Optional[str] = None
        self._loaded_at_utc: Optional[str] = None

    def load(self) -> None:
        with self._lock:
            if self._artifact is not None:
                return
            if not self.model_path.is_file():
                self._load_error = "Emergency Demand V2 artifact not found."
                return
            try:
                art = joblib.load(self.model_path)
                if not isinstance(art, dict) or "pipeline" not in art or "features" not in art:
                    raise RuntimeError("Invalid Demand V2 artifact structure.")
                if list(art["features"]) != DEMAND_V2_EXPECTED_FEATURES:
                    raise RuntimeError(
                        f"Demand V2 feature schema mismatch: expected {len(DEMAND_V2_EXPECTED_FEATURES)}, "
                        f"got {len(art['features'])}."
                    )
                if art.get("target") != "target_emergency_next_3h":
                    raise RuntimeError(f"Unexpected Demand V2 target: {art.get('target')}")
                self._artifact = art
                self._loaded_at_utc = datetime.now(timezone.utc).isoformat()
                self._load_error = None
            except Exception as exc:
                self._load_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Failed to load Emergency Demand V2 artifact")

    @property
    def is_loaded(self) -> bool:
        return self._artifact is not None

    def get_status(self) -> Dict[str, Any]:
        self.load()
        art = self._artifact or {}
        return {
            "model_name": "emergency_demand_v2",
            "display_name": "Emergency Demand Model (V2 Candidate — Poisson + Trend)",
            "model_version": str(art.get("model_version") or "v2_poisson_trend_candidate"),
            "available": self.model_path.is_file(),
            "loaded": self._artifact is not None,
            "load_error": self._load_error,
            "loaded_at_utc": self._loaded_at_utc,
            "feature_count": len(DEMAND_V2_EXPECTED_FEATURES),
            "objective": art.get("objective", "count:poisson"),
            "historical_synthetic_metrics": art.get("test_metrics"),
            "is_default_promoted": False,
        }

    def predict(
        self,
        datasets: LoadedDatasets,
        as_of_timestamp_utc: str | datetime | pd.Timestamp | None = None,
        hospital_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.load()
        if self._artifact is None:
            raise RuntimeError(f"Emergency Demand V2 unavailable: {self._load_error or 'not loaded'}")

        t0 = time.perf_counter()
        features_df, as_of = build_demand_v2_features(datasets, as_of_timestamp_utc)
        if hospital_id is not None:
            filtered = features_df.loc[features_df["hospital_id"] == hospital_id]
            if filtered.empty:
                raise KeyError(f"Hospital '{hospital_id}' not found at {as_of}.")
            features_df = filtered.reset_index(drop=True)

        preds = np.asarray(self._artifact["pipeline"].predict(features_df), dtype=float)
        if preds.shape != (len(features_df),) or not np.isfinite(preds).all():
            raise RuntimeError("Emergency Demand V2 produced invalid or non-finite predictions.")
        preds = np.maximum(0.0, preds)
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        master = datasets.master.set_index("hospital_id")
        origin_dt = as_of.to_pydatetime()
        target_start_dt = origin_dt + timedelta(hours=1)
        target_end_dt = origin_dt + timedelta(hours=3)

        rows: List[Dict[str, Any]] = []
        out_of_range = 0
        for idx in range(len(features_df)):
            f_row = features_df.iloc[idx]
            hid = str(f_row["hospital_id"])
            val = float(preds[idx])
            feat_payload = {
                c: (float(f_row[c]) if isinstance(f_row[c], (int, float, np.number)) else str(f_row[c]))
                for c in DEMAND_V2_EXPECTED_FEATURES
            }
            feat_hash = hashlib.sha256(
                json.dumps(feat_payload, sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]

            v_status = "VALID" if (math.isfinite(val) and val >= 0) else "NEGATIVE_OUT_OF_RANGE"
            if v_status != "VALID":
                out_of_range += 1

            rows.append(
                {
                    "hospital_id": hid,
                    "hospital_name": str(master.loc[hid, "hospital_name"]) if hid in master.index else hid,
                    "feature_hash": feat_hash,
                    "prediction_raw": round(val, 4),
                    "prediction_rounded": int(round(val)),
                    "current_value": int(f_row["emergency_arrivals"]),
                    "operational_capacity": None,
                    "estimated_available_advisory": None,
                    "validation_status": v_status,
                    "inputs_summary": {
                        "emergency_arrivals": int(f_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(f_row["previous_24_hour_arrivals"]),
                        "er_roll_7d": round(float(f_row["er_roll_7d"]), 3),
                        "er_roll_14d": round(float(f_row["er_roll_14d"]), 3),
                        "er_same_hour_7d_ago": int(f_row["er_same_hour_7d_ago"]),
                        "hour": int(f_row["hour"]),
                        "day_of_week": int(f_row["day_of_week"]),
                    },
                }
            )

        version = str(self._artifact.get("model_version") or "v2_poisson_trend_candidate")
        logger.info(
            "inference model=emergency_demand version=%s features=42 hospitals=%d out_of_range=%d duration_ms=%.2f as_of=%s",
            version,
            len(rows),
            out_of_range,
            duration_ms,
            as_of.isoformat(),
        )
        return {
            "status": "OK",
            "model_name": "emergency_demand",
            "display_name": "Emergency Demand Model (V2 Candidate — Poisson + Trend)",
            "model_version": version,
            "target_unit": "emergency_arrivals_next_3h_sum",
            "forecast_horizon_hours": 3,
            "target_start_timestamp_utc": target_start_dt.isoformat(),
            "target_end_timestamp_utc": target_end_dt.isoformat(),
            "data_source_label": "SYNTHETIC_TEST_PREDICTION",
            "as_of_timestamp_utc": as_of.isoformat(),
            "predicted_at_utc": datetime.now(timezone.utc).isoformat(),
            "inference_duration_ms": duration_ms,
            "feature_count": len(DEMAND_V2_EXPECTED_FEATURES),
            "hospital_count": len(rows),
            "out_of_range_count": out_of_range,
            "is_forecast": True,
            "is_confirmed_availability": False,
            "is_synthetic_data": True,
            "predictions": rows,
        }
