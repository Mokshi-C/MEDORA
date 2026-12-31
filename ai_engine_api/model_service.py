"""Centralized startup model-loading and inference service for MEDORA / MediFlow AI.

Reuses the existing read-only Phase 3 ``HospitalIntelligenceAgent`` and
``ModelRegistry`` (no retraining, no mock fallbacks, exact 35 ordered features).
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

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
        self._history_lock = threading.Lock()
        self._snapshot_cache_lock = threading.Lock()
        self._snapshot_cache: Dict[Tuple[str, int, str], Tuple[float, HospitalIntelligenceReport, Dict[str, Any]]] = {}
        self._snapshot_cache_ttl_sec = float(os.environ.get("MEDORA_FORECAST_CACHE_TTL_SECONDS", "60"))
        self._last_predictions: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._history: Deque[Dict[str, Any]] = deque(maxlen=500)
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

    @staticmethod
    def _compute_feature_hash(f_row: Any) -> str:
        """Deterministic SHA256 hash of exact 35 ordered features passed to the model."""
        import numpy as np

        feature_payload = {
            c: (float(f_row[c]) if isinstance(f_row[c], (int, float, np.number)) else str(f_row[c]))
            for c in EXPECTED_FEATURES
        }
        return hashlib.sha256(
            json.dumps(feature_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

    @staticmethod
    def _apply_overrides_to_features(
        features_df: Any,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]],
    ) -> Tuple[Any, set[str]]:
        """Apply live user-submitted bed overrides to a copied feature frame (never mutates CSVs)."""
        if not hospital_overrides:
            return features_df, set()
        df = features_df.copy()
        adjusted: set[str] = set()
        for idx in range(len(df)):
            hid = str(df.iloc[idx]["hospital_id"])
            ov = hospital_overrides.get(hid)
            if not ov:
                continue
            if str(ov.get("operating_status") or "") == "Completely Unavailable":
                continue
            changed = False
            if ov.get("available_general_beds") is not None:
                op_gen = int(df.iloc[idx]["operational_general_beds"])
                avail_gen = max(0, min(op_gen, int(ov["available_general_beds"])))
                df.at[df.index[idx], "available_general_beds"] = avail_gen
                df.at[df.index[idx], "occupied_general_beds"] = op_gen - avail_gen
                changed = True
            if ov.get("available_icu_beds") is not None:
                op_icu = int(df.iloc[idx]["operational_icu_beds"])
                avail_icu = max(0, min(op_icu, int(ov["available_icu_beds"])))
                df.at[df.index[idx], "available_icu_beds"] = avail_icu
                df.at[df.index[idx], "occupied_icu_beds"] = op_icu - avail_icu
                changed = True
            if changed:
                adjusted.add(hid)
        return df, adjusted

    def _record_prediction(
        self,
        model_name: str,
        model_version: str,
        hospital_id: str,
        prediction_raw: float,
        feature_hash: str,
        as_of_timestamp_utc: str,
        predicted_at_utc: str,
        override_applied: bool = False,
    ) -> Dict[str, Any]:
        """Track previous vs current prediction per (model_name, hospital_id) thread-safely."""
        key = (model_name, hospital_id)
        rounded_val = round(float(prediction_raw), 4)
        with self._history_lock:
            prev = self._last_predictions.get(key)
            prev_val = float(prev["prediction_raw"]) if prev is not None else None
            delta = round(rounded_val - prev_val, 4) if prev_val is not None else None
            inputs_changed = (prev["feature_hash"] != feature_hash) if prev is not None else True
            entry = {
                "model_name": model_name,
                "model_version": model_version,
                "hospital_id": hospital_id,
                "prediction_raw": rounded_val,
                "previous_prediction_raw": prev_val,
                "delta_from_previous": delta,
                "feature_hash": feature_hash,
                "previous_feature_hash": prev["feature_hash"] if prev is not None else None,
                "inputs_changed": inputs_changed,
                "as_of_timestamp_utc": as_of_timestamp_utc,
                "previous_as_of_timestamp_utc": prev["as_of_timestamp_utc"] if prev is not None else None,
                "predicted_at_utc": predicted_at_utc,
                "previous_predicted_at_utc": prev["predicted_at_utc"] if prev is not None else None,
                "override_applied": override_applied,
            }
            self._last_predictions[key] = entry
            self._history.append(entry)
            return entry

    def get_prediction_history(
        self,
        hospital_id: Optional[str] = None,
        model_name: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Return most recent recorded real inference entries (newest first)."""
        hid_norm = hospital_id.strip().upper() if hospital_id else None
        mod_norm = model_name.strip().lower() if model_name else None
        with self._history_lock:
            items = list(reversed(self._history))
        filtered: List[Dict[str, Any]] = []
        for it in items:
            if hid_norm and it["hospital_id"].upper() != hid_norm:
                continue
            if mod_norm and it["model_name"].lower() != mod_norm:
                continue
            filtered.append(it)
            if len(filtered) >= max(1, min(limit, 500)):
                break
        return filtered

    def invalidate_cache(self) -> None:
        """Immediately clear cached 50-hospital forecasts after any bed/status mutation."""
        with self._snapshot_cache_lock:
            self._snapshot_cache.clear()

    def generate_live_snapshot_with_meta(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        max_resource_staleness_minutes: int = 0,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
        force_refresh: bool = False,
    ) -> Tuple[HospitalIntelligenceReport, Dict[str, Any]]:
        """Execute real 3-model XGBoost inference across all 50 hospitals with smart TTL cache."""
        as_of_key = (
            as_of_timestamp_utc.isoformat()
            if isinstance(as_of_timestamp_utc, datetime)
            else str(as_of_timestamp_utc or "DEFAULT")
        )
        ov_sig = json.dumps(hospital_overrides or {}, sort_keys=True, separators=(",", ":"))
        cache_key = (as_of_key, int(max_resource_staleness_minutes), ov_sig)
        if not force_refresh and self._snapshot_cache_ttl_sec > 0:
            now_mono = time.monotonic()
            with self._snapshot_cache_lock:
                cached = self._snapshot_cache.get(cache_key)
                if cached is not None and (now_mono - cached[0]) <= self._snapshot_cache_ttl_sec:
                    _, rep, meta = cached
                    return rep, {**meta, "cache_hit": True}

        t0 = time.perf_counter()
        report = self.agent.generate_snapshot(
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
        cutoff = slice_as_of(
            self.agent.datasets,
            as_of_timestamp_utc=report.as_of_timestamp_utc,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
        features_df = build_inference_features(cutoff)
        features_df, adjusted_ids = self._apply_overrides_to_features(features_df, hospital_overrides)

        # If live user bed overrides exist, re-run the real 3 XGBoost pipelines on ONLY those rows.
        updated_hospitals = list(report.hospitals)
        if adjusted_ids:
            adj_df = features_df.loc[features_df["hospital_id"].isin(adjusted_ids)].reset_index(drop=True)
            adj_preds = self.agent.model_registry.predict_all(adj_df)
            adj_map: Dict[str, Tuple[float, float, float, int, int]] = {}
            for i, hid in enumerate(adj_preds.hospital_ids):
                f_row = adj_df.iloc[i]
                adj_map[hid] = (
                    float(adj_preds.general_beds_raw[i]),
                    float(adj_preds.icu_beds_raw[i]),
                    float(adj_preds.emergency_demand_raw[i]),
                    int(f_row["operational_general_beds"]),
                    int(f_row["operational_icu_beds"]),
                )
            from hospital_intelligence_agent.agent import _compute_advisory_surge_risk

            for idx, h in enumerate(updated_hospitals):
                hid = h.profile.hospital_id
                if hid not in adj_map:
                    continue
                g_raw, i_raw, d_raw, op_gen, op_icu = adj_map[hid]
                gen_util = round(g_raw / op_gen, 4) if op_gen > 0 else 0.0
                icu_util = round(i_raw / op_icu, 4) if op_icu > 0 else 0.0
                fc = h.forecast_t_plus_3h.model_copy(
                    update={
                        "predicted_occupied_general_beds_raw": round(g_raw, 4),
                        "predicted_occupied_general_beds_rounded": int(round(g_raw)),
                        "predicted_occupied_icu_beds_raw": round(i_raw, 4),
                        "predicted_occupied_icu_beds_rounded": int(round(i_raw)),
                        "predicted_emergency_arrivals_next_3h_raw": round(d_raw, 4),
                        "predicted_emergency_arrivals_next_3h_rounded": int(round(d_raw)),
                        "projected_general_utilization_ratio": gen_util,
                        "projected_icu_utilization_ratio": icu_util,
                        "general_forecast_exceeds_operational_cap": g_raw > op_gen,
                        "icu_forecast_exceeds_operational_cap": i_raw > op_icu,
                        "advisory_surge_risk_indicator": _compute_advisory_surge_risk(
                            h.dispatch_assessment.operating_status, gen_util, icu_util
                        ),
                    }
                )
                updated_hospitals[idx] = h.model_copy(update={"forecast_t_plus_3h": fc})
            report = report.model_copy(update={"hospitals": updated_hospitals})

        predicted_at_utc = datetime.now(timezone.utc).isoformat()
        as_of_iso = report.as_of_timestamp_utc.isoformat()
        feat_by_id = {str(features_df.iloc[i]["hospital_id"]): features_df.iloc[i] for i in range(len(features_df))}
        feature_hashes: Dict[str, str] = {}
        deltas: Dict[str, Dict[str, Any]] = {}
        for h in report.hospitals:
            hid = h.profile.hospital_id
            f_row = feat_by_id.get(hid)
            f_hash = self._compute_feature_hash(f_row) if f_row is not None else ""
            feature_hashes[hid] = f_hash
            ov_flag = hid in adjusted_ids
            fc = h.forecast_t_plus_3h
            dg = self._record_prediction(
                "general_beds", "synthetic_xgboost_v1", hid,
                fc.predicted_occupied_general_beds_raw, f_hash, as_of_iso, predicted_at_utc, ov_flag,
            )
            di = self._record_prediction(
                "icu_beds", "synthetic_xgboost_v1", hid,
                fc.predicted_occupied_icu_beds_raw, f_hash, as_of_iso, predicted_at_utc, ov_flag,
            )
            dd = self._record_prediction(
                "emergency_demand", "synthetic_xgboost_v1", hid,
                fc.predicted_emergency_arrivals_next_3h_raw, f_hash, as_of_iso, predicted_at_utc, ov_flag,
            )
            deltas[hid] = {
                "feature_hash": f_hash,
                "override_applied": ov_flag,
                "general_beds": {
                    "current": dg["prediction_raw"],
                    "previous": dg["previous_prediction_raw"],
                    "delta": dg["delta_from_previous"],
                },
                "icu_beds": {
                    "current": di["prediction_raw"],
                    "previous": di["previous_prediction_raw"],
                    "delta": di["delta_from_previous"],
                },
                "emergency_demand": {
                    "current": dd["prediction_raw"],
                    "previous": dd["previous_prediction_raw"],
                    "delta": dd["delta_from_previous"],
                },
            }

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        meta = {
            "source": "LIVE_XGBOOST",
            "as_of_timestamp_utc": as_of_iso,
            "predicted_at_utc": predicted_at_utc,
            "inference_duration_ms": duration_ms,
            "hospital_count": len(report.hospitals),
            "override_adjusted_hospitals": sorted(adjusted_ids),
            "feature_hashes": feature_hashes,
            "prediction_deltas": deltas,
            "models_executed": ["general_beds", "icu_beds", "emergency_demand"],
            "model_version": "synthetic_xgboost_v1",
            "is_synthetic_data": True,
            "is_confirmed_availability": False,
            "cache_hit": False,
        }
        if self._snapshot_cache_ttl_sec > 0:
            with self._snapshot_cache_lock:
                if len(self._snapshot_cache) >= 16:
                    self._snapshot_cache.clear()
                self._snapshot_cache[cache_key] = (time.monotonic(), report, meta)
        return report, meta

    def generate_live_snapshot(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        max_resource_staleness_minutes: int = 0,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> HospitalIntelligenceReport:
        """Execute real 3-model XGBoost inference across all 50 hospitals."""
        report, _ = self.generate_live_snapshot_with_meta(
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
            hospital_overrides=hospital_overrides,
        )
        return report

    def _predict_single_target(
        self,
        target_key: str,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        cutoff = slice_as_of(
            self.agent.datasets,
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=0,
        )
        features_df = build_inference_features(cutoff)
        features_df, adjusted_ids = self._apply_overrides_to_features(features_df, hospital_overrides)
        if hospital_id is not None:
            filtered = features_df.loc[features_df["hospital_id"] == hospital_id]
            if filtered.empty:
                raise KeyError(f"Hospital '{hospital_id}' not found at {cutoff.as_of_timestamp_utc}.")
            features_df = filtered.reset_index(drop=True)

        preds = self.agent.model_registry.predict_all(features_df)
        arr = getattr(preds, f"{target_key}_raw")
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        predicted_at_utc = datetime.now(timezone.utc).isoformat()
        as_of_iso = cutoff.as_of_timestamp_utc.isoformat()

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

            feature_hash = self._compute_feature_hash(f_row)
            ov_flag = hid in adjusted_ids
            hist = self._record_prediction(
                target_key,
                "synthetic_xgboost_v1",
                hid,
                val,
                feature_hash,
                as_of_iso,
                predicted_at_utc,
                override_applied=ov_flag,
            )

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
                    "override_applied": ov_flag,
                    "prediction_raw": round(val, 4),
                    "prediction_rounded": int(round(val)),
                    "previous_prediction_raw": hist["previous_prediction_raw"],
                    "delta_from_previous": hist["delta_from_previous"],
                    "previous_predicted_at_utc": hist["previous_predicted_at_utc"],
                    "inputs_changed": hist["inputs_changed"],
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
            "inference model=%s hospitals=%d out_of_range=%d overrides=%d duration_ms=%.2f as_of=%s",
            target_key,
            len(rows),
            out_of_range_count,
            len(adjusted_ids),
            duration_ms,
            as_of_iso,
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
            "as_of_timestamp_utc": as_of_iso,
            "predicted_at_utc": predicted_at_utc,
            "inference_duration_ms": duration_ms,
            "feature_count": len(EXPECTED_FEATURES),
            "hospital_count": len(rows),
            "out_of_range_count": out_of_range_count,
            "override_adjusted_hospitals": sorted(adjusted_ids),
            "is_forecast": True,
            "is_confirmed_availability": False,
            "is_synthetic_data": True,
            "predictions": rows,
        }

    def predict_general_beds(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        return self._predict_single_target("general_beds", as_of_timestamp_utc, hospital_id, hospital_overrides)

    def predict_icu_beds(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        return self._predict_single_target("icu_beds", as_of_timestamp_utc, hospital_id, hospital_overrides)

    def predict_emergency_demand(
        self,
        as_of_timestamp_utc: Optional[str | datetime] = None,
        hospital_id: Optional[str] = None,
        model_version: str = "v1",
        hospital_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        ver = (model_version or "v1").strip().lower()
        if ver in ("v2", "v2_poisson_trend_candidate"):
            res = self._demand_v2.predict(
                self.agent.datasets,
                as_of_timestamp_utc=as_of_timestamp_utc,
                hospital_id=hospital_id,
            )
            as_of_iso = res.get("as_of_timestamp_utc", "")
            pred_at = res.get("predicted_at_utc", datetime.now(timezone.utc).isoformat())
            for row in res.get("predictions") or []:
                hist = self._record_prediction(
                    "emergency_demand_v2",
                    str(res.get("model_version", "v2_poisson_trend_candidate")),
                    row["hospital_id"],
                    float(row["prediction_raw"]),
                    str(row.get("feature_hash", "")),
                    as_of_iso,
                    pred_at,
                )
                row["previous_prediction_raw"] = hist["previous_prediction_raw"]
                row["delta_from_previous"] = hist["delta_from_previous"]
                row["previous_predicted_at_utc"] = hist["previous_predicted_at_utc"]
                row["inputs_changed"] = hist["inputs_changed"]
            return res
        if ver not in ("v1", "synthetic_xgboost_v1"):
            raise ValueError(f"Unsupported emergency_demand model_version '{model_version}'. Use 'v1' or 'v2'.")
        return self._predict_single_target("emergency_demand", as_of_timestamp_utc, hospital_id, hospital_overrides)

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
