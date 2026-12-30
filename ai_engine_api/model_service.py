"""Centralized startup model-loading and inference service for MEDORA / MediFlow AI.

Reuses the existing read-only Phase 3 ``HospitalIntelligenceAgent`` and
``ModelRegistry`` (no retraining, no mock fallbacks, exact 35 ordered features).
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

logger = logging.getLogger(__name__)

from ai_engine_api.demand_v2_service import EmergencyDemandV2Service
from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.config import (
    DEFAULT_DATASETS_DIR,
    DEFAULT_MODELS_DIR,
    EXPECTED_FEATURES,
    MODEL_FILENAMES,
)
from hospital_intelligence_agent.data_loader import slice_as_of
from hospital_intelligence_agent.feature_builder import build_inference_features
from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

PROJECT_ROOT = Path(__file__).resolve().parent.parent
METRICS_JSON_PATH = PROJECT_ROOT / "mediflow_output" / "reports" / "metrics.json"


class ModelService:
    """Singleton loader ensuring the 3 XGBoost pipelines load once during FastAPI startup."""

    def __init__(
        self,
        datasets_dir: Path = DEFAULT_DATASETS_DIR,
        models_dir: Path = DEFAULT_MODELS_DIR,
    ) -> None:
        self._lock = threading.Lock()
        self.datasets_dir = Path(datasets_dir)
        self.models_dir = Path(models_dir)
        self._agent: Optional[HospitalIntelligenceAgent] = None
        self._loaded_at_utc: Optional[str] = None
        self._load_duration_ms: Optional[float] = None
        self._load_error: Optional[str] = None
        self._historical_metrics: Dict[str, Any] = self._read_historical_metrics()
        self._demand_v2 = EmergencyDemandV2Service()

    def _read_historical_metrics(self) -> Dict[str, Any]:
        if not METRICS_JSON_PATH.is_file():
            return {}
        try:
            raw = json.loads(METRICS_JSON_PATH.read_text(encoding="utf-8"))
            return {
                "synthetic_only": bool(raw.get("synthetic_only", True)),
                "test_cutoff_utc": raw.get("test_cutoff_utc"),
                "test_rows_per_target": raw.get("test_rows_per_target"),
                "general_beds": (raw.get("general_beds") or {}).get("model"),
                "icu_beds": (raw.get("icu_beds") or {}).get("model"),
                "emergency_demand": (raw.get("emergency_demand") or {}).get("model"),
            }
        except Exception:
            return {}

    def startup_load(self) -> None:
        """Load datasets and all 3 trained Joblib XGBoost pipelines exactly once."""
        with self._lock:
            if self._agent is not None:
                return
            t0 = time.perf_counter()
            try:
                self._agent = HospitalIntelligenceAgent(
                    datasets_dir=self.datasets_dir,
                    models_dir=self.models_dir,
                )
                self._demand_v2.load()
                self._load_duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._loaded_at_utc = datetime.now(timezone.utc).isoformat()
                self._load_error = None
            except Exception as exc:
                self._load_error = f"{type(exc).__name__}: {exc}"
                raise

    @property
    def agent(self) -> HospitalIntelligenceAgent:
        if self._agent is None:
            self.startup_load()
        assert self._agent is not None
        return self._agent

    def get_models_status(self) -> Dict[str, Any]:
        """Return safe logical model availability without exposing file paths or filenames."""
        display_names = {
            "general_beds": "General Beds Model",
            "icu_beds": "ICU Beds Model",
            "emergency_demand": "Emergency Demand Model",
        }
        artifacts: List[Dict[str, Any]] = []
        for model_name, filename in MODEL_FILENAMES.items():
            path = self.models_dir / filename
            artifacts.append(
                {
                    "model_name": model_name,
                    "display_name": display_names.get(model_name, model_name),
                    "model_version": "synthetic_xgboost_v1",
                    "available": path.is_file(),
                    "loaded": self._agent is not None,
                    "feature_count": len(EXPECTED_FEATURES),
                    "is_default_promoted": True,
                    "historical_synthetic_metrics": self._historical_metrics.get(model_name),
                }
            )
        artifacts.append(self._demand_v2.get_status())
        return {
            "status": "READY" if (self._agent is not None and not self._load_error) else "ERROR",
            "loaded_at_utc": self._loaded_at_utc,
            "startup_load_duration_ms": self._load_duration_ms,
            "load_error": "Model loading failed." if self._load_error else None,
            "expected_feature_count": len(EXPECTED_FEATURES),
            "synthetic_only": True,
            "is_live_hospital_data": False,
            "models": artifacts,
            "historical_metrics_note": (
                "Historical test metrics were computed on synthetic holdout rows and are "
                "strictly separate from live prediction results."
            ),
        }

    def generate_live_snapshot(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        max_resource_staleness_minutes: int = 0,
    ) -> HospitalIntelligenceReport:
        """Execute real 3-model XGBoost inference across all 50 hospitals."""
        return self.agent.generate_snapshot(
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )

    def _predict_single_target(
        self,
        target_key: str,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        cutoff = slice_as_of(
            self.agent.datasets,
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=0,
        )
        features_df = build_inference_features(cutoff)
        if hospital_id is not None:
            filtered = features_df.loc[features_df["hospital_id"] == hospital_id]
            if filtered.empty:
                raise KeyError(f"Hospital '{hospital_id}' not found at {cutoff.as_of_timestamp_utc}.")
            features_df = filtered.reset_index(drop=True)

        preds = self.agent.model_registry.predict_all(features_df)
        arr = getattr(preds, f"{target_key}_raw")
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        master = self.agent.datasets.master.set_index("hospital_id")
        display_names = {
            "general_beds": "General Beds Model",
            "icu_beds": "ICU Beds Model",
            "emergency_demand": "Emergency Demand Model",
        }
        units = {
            "general_beds": "occupied_general_beds_at_t_plus_3h",
            "icu_beds": "occupied_icu_beds_at_t_plus_3h",
            "emergency_demand": "emergency_arrivals_next_3h_sum",
        }

        import numpy as np

        origin_dt = cutoff.as_of_timestamp_utc.to_pydatetime()
        target_end_dt = origin_dt + timedelta(hours=3)
        target_start_dt = origin_dt + timedelta(hours=1 if target_key == "emergency_demand" else 3)

        rows: List[Dict[str, Any]] = []
        out_of_range_count = 0
        for idx, hid in enumerate(preds.hospital_ids):
            f_row = features_df.iloc[idx]
            val = float(arr[idx])
            h_name = str(master.loc[hid, "hospital_name"]) if hid in master.index else hid
            gen_cap = int(f_row["operational_general_beds"])
            icu_cap = int(f_row["operational_icu_beds"])

            # Deterministic SHA256 hash of exact 35 ordered features passed to the model.
            feature_payload = {
                c: (float(f_row[c]) if isinstance(f_row[c], (int, float, np.number)) else str(f_row[c]))
                for c in EXPECTED_FEATURES
            }
            feature_hash = hashlib.sha256(
                json.dumps(feature_payload, sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]

            if not math.isfinite(val):
                v_status = "NON_FINITE"
                out_of_range_count += 1
            elif val < 0:
                v_status = "NEGATIVE_OUT_OF_RANGE"
                out_of_range_count += 1
            elif target_key == "general_beds" and val > gen_cap:
                v_status = "ABOVE_OPERATIONAL_CAPACITY"
                out_of_range_count += 1
            elif target_key == "icu_beds" and val > icu_cap:
                v_status = "ABOVE_OPERATIONAL_CAPACITY"
                out_of_range_count += 1
            else:
                v_status = "VALID"

            estimated_avail: Optional[int] = None
            current_occ: Optional[int] = None
            cap_val: Optional[int] = None
            if target_key == "general_beds":
                current_occ = int(f_row["occupied_general_beds"])
                cap_val = gen_cap
                estimated_avail = max(0, gen_cap - int(round(val)))
            elif target_key == "icu_beds":
                current_occ = int(f_row["occupied_icu_beds"])
                cap_val = icu_cap
                estimated_avail = max(0, icu_cap - int(round(val)))
            else:
                current_occ = int(f_row["emergency_arrivals"])

            rows.append(
                {
                    "hospital_id": hid,
                    "hospital_name": h_name,
                    "feature_hash": feature_hash,
                    "prediction_raw": round(val, 4),
                    "prediction_rounded": int(round(val)),
                    "current_value": current_occ,
                    "operational_capacity": cap_val,
                    "estimated_available_advisory": estimated_avail,
                    "validation_status": v_status,
                    "inputs_summary": {
                        "occupied_general_beds": int(f_row["occupied_general_beds"]),
                        "available_general_beds": int(f_row["available_general_beds"]),
                        "occupied_icu_beds": int(f_row["occupied_icu_beds"]),
                        "available_icu_beds": int(f_row["available_icu_beds"]),
                        "emergency_arrivals": int(f_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(f_row["previous_24_hour_arrivals"]),
                        "hour": int(f_row["hour"]),
                        "day_of_week": int(f_row["day_of_week"]),
                    },
                }
            )

        logger.info(
            "inference model=%s hospitals=%d out_of_range=%d duration_ms=%.2f as_of=%s",
            target_key,
            len(rows),
            out_of_range_count,
            duration_ms,
            cutoff.as_of_timestamp_utc.isoformat(),
        )

        return {
            "status": "OK",
            "model_name": target_key,
            "display_name": display_names[target_key],
            "model_version": "synthetic_xgboost_v1",
            "target_unit": units[target_key],
            "forecast_horizon_hours": 3,
            "target_start_timestamp_utc": target_start_dt.isoformat(),
            "target_end_timestamp_utc": target_end_dt.isoformat(),
            "data_source_label": "SYNTHETIC_TEST_PREDICTION",
            "as_of_timestamp_utc": cutoff.as_of_timestamp_utc.isoformat(),
            "predicted_at_utc": datetime.now(timezone.utc).isoformat(),
            "inference_duration_ms": duration_ms,
            "feature_count": len(EXPECTED_FEATURES),
            "hospital_count": len(rows),
            "out_of_range_count": out_of_range_count,
            "is_forecast": True,
            "is_confirmed_availability": False,
            "is_synthetic_data": True,
            "predictions": rows,
        }

    def predict_general_beds(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._predict_single_target("general_beds", as_of_timestamp_utc, hospital_id)

    def predict_icu_beds(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._predict_single_target("icu_beds", as_of_timestamp_utc, hospital_id)

    def predict_emergency_demand(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
        model_version: str = "v1",
    ) -> Dict[str, Any]:
        ver = (model_version or "v1").strip().lower()
        if ver in ("v2", "v2_poisson_trend_candidate"):
            return self._demand_v2.predict(
                self.agent.datasets,
                as_of_timestamp_utc=as_of_timestamp_utc,
                hospital_id=hospital_id,
            )
        if ver not in ("v1", "synthetic_xgboost_v1"):
            raise ValueError(f"Unsupported emergency_demand model_version '{model_version}'. Use 'v1' or 'v2'.")
        return self._predict_single_target("emergency_demand", as_of_timestamp_utc, hospital_id)

    def compare_emergency_demand_versions(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run side-by-side live inference for both V1 (35 feat) and V2 (42 feat)."""
        v1 = self.predict_emergency_demand(as_of_timestamp_utc, hospital_id, model_version="v1")
        v2 = self.predict_emergency_demand(as_of_timestamp_utc, hospital_id, model_version="v2")
        v2_by_id = {r["hospital_id"]: r for r in v2["predictions"]}
        comparison: List[Dict[str, Any]] = []
        for r1 in v1["predictions"]:
            hid = r1["hospital_id"]
            r2 = v2_by_id.get(hid)
            if r2 is None:
                continue
            comparison.append(
                {
                    "hospital_id": hid,
                    "hospital_name": r1["hospital_name"],
                    "current_arrivals_at_t": r1["current_value"],
                    "v1_prediction_raw": r1["prediction_raw"],
                    "v2_prediction_raw": r2["prediction_raw"],
                    "delta_v2_minus_v1": round(r2["prediction_raw"] - r1["prediction_raw"], 4),
                    "v1_feature_hash": r1["feature_hash"],
                    "v2_feature_hash": r2["feature_hash"],
                }
            )
        return {
            "status": "OK",
            "as_of_timestamp_utc": v1["as_of_timestamp_utc"],
            "predicted_at_utc": datetime.now(timezone.utc).isoformat(),
            "target_unit": "emergency_arrivals_next_3h_sum",
            "v1_model_version": v1["model_version"],
            "v1_feature_count": v1["feature_count"],
            "v2_model_version": v2["model_version"],
            "v2_feature_count": v2["feature_count"],
            "default_promoted_version": "v1",
            "is_synthetic_data": True,
            "comparisons": comparison,
        }
