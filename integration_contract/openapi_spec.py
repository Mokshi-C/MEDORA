"""Phase 9: OpenAPI 3.1.0 & JSON Schema Generator for Member 2 Integration."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple, Type

from pydantic import BaseModel

from .schemas import (
    APIErrorDetail,
    BatchDispatchOptimizationRequest,
    BatchDispatchResponse,
    CONTRACT_VERSION,
    ContractSafetyFlags,
    DynamicReplanningRequest,
    EscalationActionRequest,
    EscalationActionResponse,
    HealthCheckResponse,
    HospitalIntelligenceQueryRequest,
    HospitalIntelligenceResponse,
    ReplanningResponse,
    SingleDispatchRecommendationRequest,
    SingleDispatchResponse,
    WorkflowResumeApprovalRequest,
    WorkflowStartRequest,
    WorkflowStatusResponse,
)

_SCHEMA_MODELS: Tuple[Type[BaseModel], ...] = (
    ContractSafetyFlags,
    APIErrorDetail,
    HealthCheckResponse,
    HospitalIntelligenceQueryRequest,
    HospitalIntelligenceResponse,
    SingleDispatchRecommendationRequest,
    SingleDispatchResponse,
    BatchDispatchOptimizationRequest,
    BatchDispatchResponse,
    WorkflowStartRequest,
    WorkflowResumeApprovalRequest,
    WorkflowStatusResponse,
    DynamicReplanningRequest,
    ReplanningResponse,
    EscalationActionRequest,
    EscalationActionResponse,
)


def _op(summary: str, req_model: str | None, resp_model: str, error_codes: Tuple[str, ...]) -> Dict[str, Any]:
    responses: Dict[str, Any] = {
        "200": {
            "description": f"Standardized response envelope wrapping {resp_model}.",
            "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{resp_model}"}}},
        }
    }
    for code in error_codes:
        responses[code] = {
            "description": "Structured AIErrorDetail envelope.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/APIErrorDetail"}}},
        }
    op: Dict[str, Any] = {
        "summary": summary,
        "security": [{"bearerAuth": []}],
        "parameters": [
            {"name": "X-Request-Id", "in": "header", "required": False, "schema": {"type": "string"}},
            {"name": "X-Correlation-Id", "in": "header", "required": False, "schema": {"type": "string"}},
            {"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string"}},
        ],
        "responses": responses,
    }
    if req_model is not None:
        op["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{req_model}"}}},
        }
    return op


def build_openapi_spec() -> Dict[str, Any]:
    """Generate a valid OpenAPI 3.1.0 specification derived directly from Pydantic DTOs."""
    schemas: Dict[str, Any] = {}
    defs_pool: Dict[str, Any] = {}

    for model in _SCHEMA_MODELS:
        raw_schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        defs = raw_schema.pop("$defs", {})
        defs_pool.update(defs)
        schemas[model.__name__] = raw_schema
    # Merge referenced sub-schemas without overwriting top-level DTOs.
    for k, v in defs_pool.items():
        schemas.setdefault(k, v)

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "MediFlow AI — Engine Integration Contract",
            "version": CONTRACT_VERSION,
            "description": (
                "Standardized Member 1 (AI Engine) <-> Member 2 (FastAPI/DB/Frontend) contract. "
                "SYNTHETIC DEMONSTRATION DATA ONLY. Human approval is strictly mandatory; "
                "no automatic bed reservation, patient transfer, or ambulance dispatch."
            ),
        },
        "servers": [{"url": "/api/v1", "description": "Member 2 FastAPI base path (proposed)"}],
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "Owned by Member 2 auth infrastructure.",
                }
            },
            "schemas": schemas,
        },
        "paths": {
            "/health": {
                "get": {
                    "summary": "AI Engine health and runtime capability probe",
                    "responses": {
                        "200": {
                            "description": "HealthCheckResponse",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/HealthCheckResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/ai/hospital-intelligence": {
                "post": _op(
                    "Generate or validate 50-hospital intelligence report (Phase 3)",
                    "HospitalIntelligenceQueryRequest",
                    "HospitalIntelligenceResponse",
                    ("409", "422", "500"),
                )
            },
            "/ai/dispatch/recommend": {
                "post": _op(
                    "Single-patient dispatch recommendation with hard compatibility gate (Phase 4)",
                    "SingleDispatchRecommendationRequest",
                    "SingleDispatchResponse",
                    ("409", "422", "500"),
                )
            },
            "/ai/optimization/batch": {
                "post": _op(
                    "Multi-patient CP-SAT batch optimization, conflicts & escalation (Phase 5)",
                    "BatchDispatchOptimizationRequest",
                    "BatchDispatchResponse",
                    ("409", "422", "504", "500"),
                )
            },
            "/ai/workflows/start": {
                "post": _op(
                    "Start 8-node LangGraph workflow pausing at human_approval interrupt (Phase 6)",
                    "WorkflowStartRequest",
                    "WorkflowStatusResponse",
                    ("409", "422", "504", "500"),
                )
            },
            "/ai/workflows/{workflow_id}/approve": {
                "post": _op(
                    "Resume paused LangGraph interrupt with validated human decision (Phase 6)",
                    "WorkflowResumeApprovalRequest",
                    "WorkflowStatusResponse",
                    ("403", "409", "422", "500"),
                )
            },
            "/ai/replanning/evaluate": {
                "post": _op(
                    "Detect changes, reassess, reoptimize & explain recommendation diff (Phase 7)",
                    "DynamicReplanningRequest",
                    "ReplanningResponse",
                    ("409", "422", "429", "504", "500"),
                )
            },
            "/ai/escalations/{emergency_id}/actions": {
                "post": _op(
                    "Apply human-only escalation lifecycle transition with append-only audit (Phase 5.6)",
                    "EscalationActionRequest",
                    "EscalationActionResponse",
                    ("403", "409", "422", "500"),
                )
            },
        },
    }


def export_openapi_spec(output_path: Path) -> Path:
    target = Path(output_path).resolve()
    if "mediflow_output" in {p.lower() for p in target.parts}:
        raise ValueError(f"Refusing to write OpenAPI spec inside mediflow_output/: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    spec = build_openapi_spec()
    target.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    return target


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "generated" / "openapi_v1.json"
    saved = export_openapi_spec(out)
    print(f"OpenAPI 3.1.0 spec written to: {saved}")
