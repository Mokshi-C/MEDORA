"""Phase 9: Standardized Integration Contract DTOs (Member 1 AI Engine <-> Member 2 Backend).

Framework-agnostic Pydantic v2 request/response contracts, error codes, HTTP
status mappings, and immutable safety flags shared across the API boundary.
Zero FastAPI, SQLAlchemy, PostgreSQL, Supabase, React, or WebSocket dependencies.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Generic, List, Literal, Mapping, Optional, TypeVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from dynamic_replanning.schemas import ReplanningEvent, ReplanningResult
from hospital_intelligence_agent.schemas import (
    DispatchRequestConstraints,
    HospitalIntelligenceReport,
)
from intelligent_dispatch_agent.agent import DispatchRecommendationReport
from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from mediflow_orchestrator.state import (
    DEFAULT_MAX_APPROVAL_PAUSE_MINUTES,
    HumanApprovalDecision,
    HumanApprovalPayload,
    OrchestratedDispatchReport,
    OrchestratedPipelineStatus,
)
from resource_optimization_engine.escalation import (
    EscalationStatus,
    UnassignedEscalationRecord,
    _validate_human_reviewer_id,
)
from resource_optimization_engine.pipeline import BatchDispatchRecommendationReport
from resource_optimization_engine.schemas import OptimizationObjective

CONTRACT_VERSION = "1.0.0"
T = TypeVar("T")


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value.astimezone(timezone.utc)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class AIErrorCode(str, Enum):
    """Canonical error codes emitted across Member 1 <-> Member 2 boundaries."""

    INVALID_PATIENT_REQUEST = "INVALID_PATIENT_REQUEST"
    DUPLICATE_EMERGENCY_ID = "DUPLICATE_EMERGENCY_ID"
    DUPLICATE_WORKFLOW_ID = "DUPLICATE_WORKFLOW_ID"
    DUPLICATE_EVENT_IGNORED = "DUPLICATE_EVENT_IGNORED"
    DATA_STALE_OR_INVALID = "DATA_STALE_OR_INVALID"
    STALE_APPROVAL_BLOCKED = "STALE_APPROVAL_BLOCKED"
    UNAUTHORIZED_REVIEWER = "UNAUTHORIZED_REVIEWER"
    INVALID_HUMAN_APPROVAL = "INVALID_HUMAN_APPROVAL"
    INVALID_ESCALATION_TRANSITION = "INVALID_ESCALATION_TRANSITION"
    NO_SUITABLE_HOSPITAL = "NO_SUITABLE_HOSPITAL"
    SOLVER_TIMEOUT = "SOLVER_TIMEOUT"
    MAX_REPLANNING_CYCLES_EXCEEDED = "MAX_REPLANNING_CYCLES_EXCEEDED"
    COMPONENT_FAILURE = "COMPONENT_FAILURE"
    NOT_FOUND = "NOT_FOUND"


ERROR_HTTP_STATUS_MAP: Dict[AIErrorCode, int] = {
    AIErrorCode.INVALID_PATIENT_REQUEST: 422,
    AIErrorCode.DUPLICATE_EMERGENCY_ID: 409,
    AIErrorCode.DUPLICATE_WORKFLOW_ID: 409,
    AIErrorCode.DUPLICATE_EVENT_IGNORED: 200,
    AIErrorCode.DATA_STALE_OR_INVALID: 409,
    AIErrorCode.STALE_APPROVAL_BLOCKED: 409,
    AIErrorCode.UNAUTHORIZED_REVIEWER: 403,
    AIErrorCode.INVALID_HUMAN_APPROVAL: 422,
    AIErrorCode.INVALID_ESCALATION_TRANSITION: 409,
    AIErrorCode.NO_SUITABLE_HOSPITAL: 200,
    AIErrorCode.SOLVER_TIMEOUT: 504,
    AIErrorCode.MAX_REPLANNING_CYCLES_EXCEEDED: 429,
    AIErrorCode.COMPONENT_FAILURE: 500,
    AIErrorCode.NOT_FOUND: 404,
}


class ContractSafetyFlags(_StrictModel):
    """Immutable safety attestation attached to every AI Engine API response."""

    requires_human_approval: Literal[True] = True
    automatic_dispatch_performed: Literal[False] = False
    automatic_bed_reservation_performed: Literal[False] = False
    automatic_ambulance_dispatch_performed: Literal[False] = False
    automatic_patient_move_performed: Literal[False] = False
    automatic_hospital_cancellation_performed: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    llm_used_for_clinical_decisions: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False


class APIErrorDetail(_StrictModel):
    """Structured machine-readable error payload."""

    code: AIErrorCode
    message: str = Field(min_length=1)
    http_status: int = Field(ge=200, le=599)
    stage: Optional[str] = None
    retryable: bool = False
    details: Dict[str, Any] = Field(default_factory=dict)


class APIResponseEnvelope(_StrictModel, Generic[T]):
    """Standard versioned response envelope for every Member 2 REST endpoint."""

    contract_version: str = CONTRACT_VERSION
    request_id: str = Field(default_factory=lambda: f"req-{uuid4().hex[:12]}")
    correlation_id: Optional[str] = None
    status: Literal["OK", "ERROR", "ESCALATED", "INTERRUPTED"]
    data: Optional[T] = None
    error: Optional[APIErrorDetail] = None
    warnings: List[str] = Field(default_factory=list)
    safety_flags: ContractSafetyFlags = Field(default_factory=ContractSafetyFlags)
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("timestamp_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "timestamp_utc")


# ---------------------------------------------------------------------------
# Endpoint Request DTOs
# ---------------------------------------------------------------------------


class HospitalIntelligenceQueryRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/hospital-intelligence."""

    as_of_timestamp_utc: Optional[datetime] = None
    constraints: Optional[DispatchRequestConstraints] = None
    max_resource_staleness_minutes: int = Field(
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES, ge=0
    )

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _tz_opt_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None


class SingleDispatchRecommendationRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/dispatch/recommend."""

    patient_request: PatientDispatchRequest
    report_source_path: Optional[str] = None
    require_constraints_match: bool = False
    max_report_age_minutes: int = Field(default=DEFAULT_MAX_REPORT_AGE_MINUTES, ge=0)
    max_resource_staleness_minutes: int = Field(
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES, ge=0
    )
    travel_time_minutes_by_hospital: Optional[Dict[str, float]] = None
    travel_time_verified_road_network: bool = False
    allow_duplicate: bool = False


class BatchDispatchOptimizationRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/optimization/batch."""

    optimization_id: str = Field(min_length=1, max_length=128)
    requests: List[Dict[str, Any]] = Field(min_length=1)
    report_source_path: Optional[str] = None
    as_of_timestamp_utc: Optional[datetime] = None
    optimization_objective: OptimizationObjective = (
        OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST
    )
    max_optimization_time_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    max_report_age_minutes: int = Field(default=DEFAULT_MAX_REPORT_AGE_MINUTES, ge=0)
    max_resource_staleness_minutes: int = Field(
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES, ge=0
    )

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _tz_opt_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None


class WorkflowStartRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/workflows/start."""

    workflow_id: str = Field(min_length=1, max_length=128)
    optimization_id: str = Field(min_length=1, max_length=128)
    raw_requests: List[Dict[str, Any]] = Field(min_length=1)
    as_of_timestamp_utc: Optional[datetime] = None
    report_source_path: Optional[str] = None
    optimization_objective: OptimizationObjective = (
        OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST
    )
    max_optimization_time_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    max_report_age_minutes: int = Field(default=DEFAULT_MAX_REPORT_AGE_MINUTES, ge=0)
    max_resource_staleness_minutes: int = Field(
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES, ge=0
    )
    max_approval_pause_minutes: int = Field(default=DEFAULT_MAX_APPROVAL_PAUSE_MINUTES, ge=0)
    include_phase4_ranking_context: bool = True

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _tz_opt_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None


class WorkflowResumeApprovalRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/workflows/{workflow_id}/approve."""

    workflow_id: str = Field(min_length=1, max_length=128)
    decision: HumanApprovalDecision


class DynamicReplanningRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/replanning/evaluate."""

    previous_optimization_id: str = Field(min_length=1, max_length=128)
    previous_workflow_id: Optional[str] = None
    replan_version: int = Field(default=2, ge=2)
    max_replanning_cycles: int = Field(default=5, ge=1, le=20)
    previous_report: HospitalIntelligenceReport
    updated_report: HospitalIntelligenceReport
    previous_requests: List[PatientDispatchRequest]
    current_requests: List[PatientDispatchRequest]
    external_events: List[ReplanningEvent] = Field(default_factory=list)
    reference_timestamp_utc: Optional[datetime] = None
    max_report_age_minutes: int = Field(default=DEFAULT_MAX_REPORT_AGE_MINUTES, ge=0)
    max_resource_staleness_minutes: int = Field(
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES, ge=0
    )
    optimization_objective: OptimizationObjective = (
        OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST
    )
    max_optimization_time_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    force_reoptimize: bool = False

    @field_validator("reference_timestamp_utc")
    @classmethod
    def _tz_opt_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "reference_timestamp_utc") if value is not None else None


class EscalationActionRequest(_StrictModel):
    """Request DTO for POST /api/v1/ai/escalations/{emergency_id}/actions."""

    record: UnassignedEscalationRecord
    new_status: EscalationStatus
    reviewer_id: str = Field(min_length=1, max_length=128)
    reviewer_note: str = Field(min_length=1, max_length=2000)
    timestamp_utc: datetime

    @field_validator("reviewer_id")
    @classmethod
    def _human_only(cls, value: str) -> str:
        return _validate_human_reviewer_id(value)

    @field_validator("timestamp_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "timestamp_utc")


# ---------------------------------------------------------------------------
# Endpoint Response Data DTOs
# ---------------------------------------------------------------------------


class HealthCheckResponse(_StrictModel):
    """Response DTO for GET /api/v1/health."""

    contract_version: str = CONTRACT_VERSION
    service: str = "mediflow-ai-engine"
    ortools_available: bool
    langgraph_available: bool
    models_loaded_count: int = Field(ge=0)
    expected_hospital_count: int = 50
    synthetic_data_only: Literal[True] = True
    is_live_hospital_data: Literal[False] = False


class HospitalIntelligenceResponse(_StrictModel):
    report: HospitalIntelligenceReport


class SingleDispatchResponse(_StrictModel):
    recommendation: DispatchRecommendationReport


class BatchDispatchResponse(_StrictModel):
    report: BatchDispatchRecommendationReport


class WorkflowStatusResponse(_StrictModel):
    workflow_id: str
    pipeline_status: OrchestratedPipelineStatus
    interrupted_for_human_approval: bool
    human_approval_payload: Optional[HumanApprovalPayload] = None
    final_recommendation: Optional[OrchestratedDispatchReport] = None


class ReplanningResponse(_StrictModel):
    result: ReplanningResult


class EscalationActionResponse(_StrictModel):
    updated_record: UnassignedEscalationRecord


__all__ = [
    "AIErrorCode",
    "APIErrorDetail",
    "APIResponseEnvelope",
    "BatchDispatchOptimizationRequest",
    "BatchDispatchResponse",
    "CONTRACT_VERSION",
    "ContractSafetyFlags",
    "DynamicReplanningRequest",
    "ERROR_HTTP_STATUS_MAP",
    "EscalationActionRequest",
    "EscalationActionResponse",
    "HealthCheckResponse",
    "HospitalIntelligenceQueryRequest",
    "HospitalIntelligenceResponse",
    "SingleDispatchRecommendationRequest",
    "SingleDispatchResponse",
    "WorkflowResumeApprovalRequest",
    "WorkflowStartRequest",
    "WorkflowStatusResponse",
    "ReplanningResponse",
]
