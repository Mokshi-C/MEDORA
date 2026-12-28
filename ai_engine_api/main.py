"""Optional thin local FastAPI bridge exposing Member 1's Phase 9 integration contract.

Strictly wraps the existing ``integration_contract.MediFlowAIEngineAdapter`` without
modifying Phases 1-9, inventing mock predictions, or bypassing Windows DLL policies.

Run locally with:
    C:\\Users\\merwi\\anaconda3\\python.exe -m uvicorn ai_engine_api.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from integration_contract.adapter import MediFlowAIEngineAdapter
from integration_contract.schemas import (
    BatchDispatchOptimizationRequest,
    DynamicReplanningRequest,
    EscalationActionRequest,
    HospitalIntelligenceQueryRequest,
    SingleDispatchRecommendationRequest,
    WorkflowResumeApprovalRequest,
    WorkflowStartRequest,
)

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
ML_VALIDATION_PATH = PROJECT_ROOT / "phase8_output" / "ml_validation_report.json"
BENCHMARK_PATH = PROJECT_ROOT / "phase8_output" / "phase8_benchmark_report.json"

app = FastAPI(
    title="MEDORA / MediFlow AI — Local Engine Integration Bridge",
    version="1.0.0",
    description=(
        "Thin FastAPI wrapper exposing the verified Phase 9 integration contract. "
        "Does not expose model artifacts, secrets, or mock predictions. "
        "SYNTHETIC DEMONSTRATION DATA ONLY — human approval is mandatory."
    ),
)

_DEFAULT_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
]
_extra_origins = [
    o.strip()
    for o in os.environ.get("CORS_ALLOW_ORIGINS", "").split(",")
    if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=[*_DEFAULT_ORIGINS, *_extra_origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Lazily populated singleton — avoids 27s CSV/model cold-start unless live inference is requested.
_adapter = MediFlowAIEngineAdapter()


def _to_http_response(envelope: Any) -> JSONResponse:
    status_code = 200
    if envelope.status == "ERROR" and envelope.error is not None:
        status_code = int(envelope.error.http_status)
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))


@app.get("/api/v1/health")
def health(x_correlation_id: Optional[str] = Header(default=None)) -> JSONResponse:
    return _to_http_response(_adapter.health_check(correlation_id=x_correlation_id))


@app.post("/api/v1/ai/hospital-intelligence")
def hospital_intelligence(
    req: HospitalIntelligenceQueryRequest,
    live_inference: bool = Query(
        default=False,
        description="Set true to run live XGBoost inference across all 50 hospitals (~27s cold start on first call).",
    ),
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    report_path = None if live_inference else REPORT_JSON_PATH
    return _to_http_response(
        _adapter.get_hospital_intelligence(
            req=req,
            report_source_path=report_path,
            correlation_id=x_correlation_id,
        )
    )


# Cache only the immutable pre-generated snapshot's own timestamp so requests for any
# other timestamp ALWAYS trigger real live XGBoost inference instead of stale JSON.
_SNAPSHOT_AS_OF_UTC: Optional[datetime] = None
if REPORT_JSON_PATH.is_file():
    try:
        _raw_ts = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8")).get("as_of_timestamp_utc")
        if isinstance(_raw_ts, str):
            _SNAPSHOT_AS_OF_UTC = datetime.fromisoformat(_raw_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        _SNAPSHOT_AS_OF_UTC = None


def _resolve_report_path(
    explicit_path: Optional[str],
    requested_ts: Optional[datetime],
    force_live: bool = False,
) -> Optional[str]:
    if force_live:
        return None
    if explicit_path is not None:
        return explicit_path
    if not REPORT_JSON_PATH.is_file():
        return None
    if requested_ts is not None and _SNAPSHOT_AS_OF_UTC is not None:
        req_utc = requested_ts.astimezone(timezone.utc)
        if req_utc != _SNAPSHOT_AS_OF_UTC:
            return None
    return str(REPORT_JSON_PATH)


@app.post("/api/v1/ai/dispatch/recommend")
def recommend_dispatch(
    req: SingleDispatchRecommendationRequest,
    live_inference: bool = Query(default=False, description="Force live XGBoost inference."),
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    resolved = _resolve_report_path(
        req.report_source_path,
        req.patient_request.request_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.recommend_single_dispatch(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/optimization/batch")
def batch_optimization(
    req: BatchDispatchOptimizationRequest,
    live_inference: bool = Query(default=False, description="Force live XGBoost inference."),
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    resolved = _resolve_report_path(
        req.report_source_path,
        req.as_of_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.run_batch_optimization(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/workflows/start")
def workflow_start(
    req: WorkflowStartRequest,
    live_inference: bool = Query(default=False, description="Force live XGBoost inference."),
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    resolved = _resolve_report_path(
        req.report_source_path,
        req.as_of_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.start_orchestrated_workflow(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/workflows/{workflow_id}/approve")
def workflow_approve(
    workflow_id: str,
    req: WorkflowResumeApprovalRequest,
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    effective_req = req.model_copy(update={"workflow_id": workflow_id})
    return _to_http_response(
        _adapter.resume_orchestrated_workflow(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/replanning/evaluate")
def evaluate_replanning(
    req: DynamicReplanningRequest,
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    return _to_http_response(
        _adapter.evaluate_dynamic_replanning(req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/escalations/{emergency_id}/actions")
def escalation_action(
    emergency_id: str,
    req: EscalationActionRequest,
    x_correlation_id: Optional[str] = Header(default=None),
) -> JSONResponse:
    _ = emergency_id
    return _to_http_response(
        _adapter.apply_escalation_action(req, correlation_id=x_correlation_id)
    )


@app.get("/api/v1/ai/validation/ml")
def ml_validation_report() -> Dict[str, Any]:
    if not ML_VALIDATION_PATH.is_file():
        return {"status": "ERROR", "message": "ml_validation_report.json not found."}
    return json.loads(ML_VALIDATION_PATH.read_text(encoding="utf-8"))


@app.get("/api/v1/ai/validation/benchmarks")
def benchmark_report() -> Dict[str, Any]:
    if not BENCHMARK_PATH.is_file():
        return {"status": "ERROR", "message": "phase8_benchmark_report.json not found."}
    return json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))


class WhatIfPredictionRequest(BaseModel):
    hospital_id: str = Field(default="H023", min_length=1, max_length=32)
    as_of_timestamp_utc: str = Field(default="2025-06-29T20:00:00Z")
    general_occupancy_pct: float = Field(ge=0.0, le=100.0)
    icu_occupancy_pct: float = Field(ge=0.0, le=100.0)
    emergency_arrivals_per_hour: int = Field(ge=0, le=100)
    sync_lags_and_rolling: bool = Field(default=True)


@app.post("/api/v1/ai/predictions/simulate")
def simulate_predictions(req: WhatIfPredictionRequest) -> JSONResponse:
    """Run real 3-model XGBoost what-if inference on modified hospital inputs.

    Never mutates CSV datasets, saved models, or confirmed available bed capacity.
    """
    import pandas as pd

    from hospital_intelligence_agent.config import EXPECTED_FEATURES
    from hospital_intelligence_agent.data_loader import slice_as_of
    from hospital_intelligence_agent.feature_builder import build_inference_features

    try:
        agent = _adapter._get_phase3_agent()
        cutoff = slice_as_of(
            agent.datasets,
            as_of_timestamp_utc=req.as_of_timestamp_utc,
            max_resource_staleness_minutes=0,
        )
        features_df = build_inference_features(cutoff)
        matches = features_df.loc[features_df["hospital_id"] == req.hospital_id]
        if matches.empty:
            return JSONResponse(
                status_code=404,
                content={"status": "ERROR", "message": f"Hospital '{req.hospital_id}' not found."},
            )

        base_row = matches.iloc[0].copy()
        gen_cap = int(base_row["operational_general_beds"])
        icu_cap = int(base_row["operational_icu_beds"])

        sim_row = base_row.copy()
        gen_occ = int(round(gen_cap * (req.general_occupancy_pct / 100.0)))
        icu_occ = int(round(icu_cap * (req.icu_occupancy_pct / 100.0)))
        er_hr = int(req.emergency_arrivals_per_hour)

        sim_row["occupied_general_beds"] = gen_occ
        sim_row["available_general_beds"] = max(0, gen_cap - gen_occ)
        sim_row["occupied_icu_beds"] = icu_occ
        sim_row["available_icu_beds"] = max(0, icu_cap - icu_occ)
        sim_row["emergency_arrivals"] = er_hr
        sim_row["emergency_ward_occupancy"] = max(0, int(round(er_hr * 1.4)))

        if req.sync_lags_and_rolling:
            sim_row["gen_occ_lag1"] = float(gen_occ)
            sim_row["gen_occ_lag3"] = float(gen_occ)
            sim_row["gen_occ_lag24"] = float(gen_occ)
            sim_row["gen_occ_roll6_including_t"] = float(gen_occ)
            sim_row["gen_occ_roll24_including_t"] = float(gen_occ)
            sim_row["icu_occ_lag1"] = float(icu_occ)
            sim_row["icu_occ_lag3"] = float(icu_occ)
            sim_row["icu_occ_lag24"] = float(icu_occ)
            sim_row["icu_occ_roll6_including_t"] = float(icu_occ)
            sim_row["icu_occ_roll24_including_t"] = float(icu_occ)
            sim_row["previous_hour_arrivals"] = er_hr
            sim_row["previous_3_hour_arrivals"] = er_hr * 3
            sim_row["previous_24_hour_arrivals"] = er_hr * 24
            sim_row["cardiac_cases"] = max(0, int(round(er_hr * 0.25)))
            sim_row["trauma_cases"] = max(0, int(round(er_hr * 0.25)))
            sim_row["respiratory_cases"] = max(0, int(round(er_hr * 0.20)))
            sim_row["neurological_cases"] = max(0, int(round(er_hr * 0.15)))
            sim_row["other_emergency_cases"] = max(
                0,
                er_hr
                - (
                    sim_row["cardiac_cases"]
                    + sim_row["trauma_cases"]
                    + sim_row["respiratory_cases"]
                    + sim_row["neurological_cases"]
                ),
            )

        both_df = pd.DataFrame([base_row, sim_row]).reset_index(drop=True)[EXPECTED_FEATURES]
        preds = agent.model_registry.predict_all(both_df)

        return JSONResponse(
            status_code=200,
            content={
                "status": "OK",
                "hospital_id": req.hospital_id,
                "as_of_timestamp_utc": str(cutoff.as_of_timestamp_utc.isoformat()),
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "is_what_if_simulation": True,
                "is_synthetic_data": True,
                "forecast_used_as_capacity": False,
                "operational_capacity": {
                    "general_beds": gen_cap,
                    "icu_beds": icu_cap,
                },
                "baseline": {
                    "inputs": {
                        "occupied_general_beds": int(base_row["occupied_general_beds"]),
                        "occupied_icu_beds": int(base_row["occupied_icu_beds"]),
                        "emergency_arrivals": int(base_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(base_row["previous_24_hour_arrivals"]),
                    },
                    "predictions": {
                        "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[0]), 2),
                        "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[0]), 2),
                        "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[0]), 2),
                    },
                },
                "scenario": {
                    "inputs": {
                        "occupied_general_beds": int(sim_row["occupied_general_beds"]),
                        "available_general_beds": int(sim_row["available_general_beds"]),
                        "occupied_icu_beds": int(sim_row["occupied_icu_beds"]),
                        "available_icu_beds": int(sim_row["available_icu_beds"]),
                        "emergency_arrivals": int(sim_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(sim_row["previous_24_hour_arrivals"]),
                    },
                    "predictions": {
                        "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[1]), 2),
                        "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[1]), 2),
                        "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[1]), 2),
                    },
                },
                "deltas": {
                    "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[1] - preds.general_beds_raw[0]), 2),
                    "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[1] - preds.icu_beds_raw[0]), 2),
                    "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[1] - preds.emergency_demand_raw[0]), 2),
                },
            },
        )
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"status": "ERROR", "message": f"{type(exc).__name__}: {exc}"},
        )
