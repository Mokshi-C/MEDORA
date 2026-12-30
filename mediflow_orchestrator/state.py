"""Phase 6 Step 6.2: LangGraph Shared State, Human Approval & Audit Schemas.

Defines strictly validated, JSON-serializable state structures for coordinating
MediFlow Phases 3, 4, and 5 via LangGraph without modifying any Phase 1-5
production modules or introducing an LLM into clinical decision-making.

Safety invariants:
- NO LLM diagnosis, severity assessment, or automated approval authority.
- Reuses Phase 5 ``escalation._validate_human_reviewer_id`` and ``_ensure_utc``.
- Phase 4 single-patient ranking summaries are OPTIONAL, READ-ONLY reviewer
  context (``advisory_only=True``, ``overrides_cp_sat_result=False``).
- Resuming a paused human-approval interrupt re-validates hospital data
  freshness; stale data blocks approval and sets ``requires_reassessment=True``.
- ``automatic_dispatch_performed=False``, ``requires_human_approval=True``,
  ``bed_reserved=False``, ``ambulance_dispatched=False``,
  ``forecast_used_as_capacity=False``, ``llm_used_for_clinical_decisions=False``.
"""
from __future__ import annotations

import operator
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Dict, List, Literal, Mapping, Optional, Sequence, Set, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hospital_intelligence_agent.schemas import DataProvenance
from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DataFreshnessInfo,
)
from resource_optimization_engine.conflict_handler import ResourceConflictReport
from resource_optimization_engine.escalation import (
    EscalationReport,
    UnauthorizedReviewerError,
    _ensure_utc,
    _validate_human_reviewer_id,
)
from resource_optimization_engine.pipeline import RejectedBatchRequest
from resource_optimization_engine.resource_constraints import ResourceConstraintReport
from resource_optimization_engine.schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationResult,
    PatientAssignment,
    UnassignedPatient,
)

SCHEMA_VERSION = "1.0.0"
DEFAULT_MAX_APPROVAL_PAUSE_MINUTES = 15

OrchestratedPipelineStatus = Literal[
    "INITIALIZED",
    "RECOMMENDED",
    "PARTIAL_RECOMMENDED_WITH_ESCALATION",
    "NO_SUITABLE_ASSIGNMENTS",
    "DATA_STALE_ESCALATED",
    "INVALID_BATCH",
    "SOLVER_TIMEOUT_ESCALATED",
    "COMPONENT_FAILURE_ESCALATED",
    "AWAITING_HUMAN_APPROVAL",
    "REASSESSMENT_REQUIRED",
    "APPROVED_FOR_MANUAL_DISPATCH",
    "PARTIALLY_APPROVED_FOR_MANUAL_DISPATCH",
    "ESCALATED_EXTERNAL",
    "REJECTED_BY_HUMAN_REVIEWER",
]

NodeExecutionStatus = Literal[
    "PASS",
    "SKIPPED",
    "FAILED",
    "INTERRUPTED",
    "REASSESSMENT_REQUIRED",
]

FreshnessReasonCode = Literal[
    "FRESH",
    "PAUSE_WINDOW_EXCEEDED",
    "DATA_AGE_EXCEEDED",
    "CLOCK_REGRESSION_DETECTED",
    "MISSING_TIMESTAMP",
]


class WorkflowStateError(ValueError):
    """Base error for Phase 6 LangGraph state and validation failures."""


class InvalidHumanApprovalError(WorkflowStateError):
    """Raised when a human approval decision fails validation."""


class StaleApprovalDataError(WorkflowStateError):
    """Raised when a reviewer attempts to approve stale hospital availability."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class NodeAuditEntry(_StrictModel):
    """Append-only execution record for one LangGraph node invocation."""

    node_name: str = Field(min_length=1, max_length=128)
    status: NodeExecutionStatus
    started_at_utc: datetime
    completed_at_utc: datetime
    duration_ms: float = Field(ge=0.0)
    message: str = Field(min_length=1)
    details: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("started_at_utc", "completed_at_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "node_audit_timestamp_utc")

    @model_validator(mode="after")
    def _monotonic(self) -> "NodeAuditEntry":
        if self.completed_at_utc < self.started_at_utc:
            raise ValueError("completed_at_utc must be >= started_at_utc.")
        return self


class Phase4AdvisoryRankingSummary(_StrictModel):
    """Optional, read-only Phase 4 single-patient ranking context for human reviewers.

    Strictly advisory: NEVER overrides Phase 5 CP-SAT multi-patient assignments.
    """

    emergency_id: str = Field(min_length=1, max_length=128)
    patient_id: str = Field(min_length=1, max_length=128)
    top_ranked_hospital_id: Optional[str] = None
    ranked_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    distance_note: str = (
        "Haversine straight-line geographic distance (km), NOT road or ambulance travel time."
    )
    warnings: List[str] = Field(default_factory=list)
    advisory_only: Literal[True] = True
    overrides_cp_sat_result: Literal[False] = False
    forecast_used_for_ranking: Literal[False] = False


class HumanApprovalDecisionType(str, Enum):
    """Permitted outcomes from a genuine human reviewer resuming an interrupt."""

    APPROVED = "APPROVED"
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
    ESCALATED_EXTERNAL = "ESCALATED_EXTERNAL"
    REJECTED = "REJECTED"


class HumanApprovalDecision(_StrictModel):
    """Validated human-in-the-loop decision supplied when resuming LangGraph interrupt."""

    reviewer_id: str = Field(min_length=1, max_length=128)
    decision: HumanApprovalDecisionType
    approved_emergency_ids: List[str] = Field(default_factory=list)
    reviewer_note: str = Field(min_length=1, max_length=2000)
    decided_at_utc: datetime
    actor_type: Literal["HUMAN"] = "HUMAN"
    llm_approved: Literal[False] = False
    auto_dispatched: Literal[False] = False

    @field_validator("reviewer_id")
    @classmethod
    def _human_only(cls, value: str) -> str:
        # Reuses Phase 5 anti-LLM/anti-automation reviewer identity guard.
        return _validate_human_reviewer_id(value)

    @field_validator("reviewer_note")
    @classmethod
    def _non_blank_note(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reviewer_note must be non-empty.")
        return cleaned

    @field_validator("decided_at_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "decided_at_utc")

    @field_validator("approved_emergency_ids")
    @classmethod
    def _dedup_clean_eids(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen: Set[str] = set()
        for raw in value:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("approved_emergency_ids entries must be non-empty strings.")
            eid = raw.strip()
            if eid not in seen:
                seen.add(eid)
                cleaned.append(eid)
        return cleaned

    @model_validator(mode="after")
    def _check_decision_shape(self) -> "HumanApprovalDecision":
        if self.decision in (
            HumanApprovalDecisionType.REJECTED,
            HumanApprovalDecisionType.ESCALATED_EXTERNAL,
        ):
            if self.approved_emergency_ids:
                raise ValueError(
                    f"decision='{self.decision.value}' cannot include approved_emergency_ids."
                )
        elif self.decision in (
            HumanApprovalDecisionType.APPROVED,
            HumanApprovalDecisionType.PARTIALLY_APPROVED,
        ):
            if not self.approved_emergency_ids:
                raise ValueError(
                    f"decision='{self.decision.value}' requires at least one emergency_id "
                    "in approved_emergency_ids."
                )
        return self


class ApprovalFreshnessCheckResult(_StrictModel):
    """Result of validating hospital data freshness when a paused workflow resumes."""

    is_fresh: bool
    requires_reassessment: bool
    as_of_timestamp_utc: Optional[datetime] = None
    paused_at_utc: Optional[datetime] = None
    resumed_at_utc: datetime
    pause_duration_minutes: Optional[float] = Field(default=None, ge=0.0)
    data_age_minutes: Optional[float] = Field(default=None, ge=0.0)
    max_approval_pause_minutes: int = Field(ge=0)
    max_data_age_minutes: int = Field(ge=0)
    reason_code: FreshnessReasonCode
    detail: str

    @field_validator("as_of_timestamp_utc", "paused_at_utc")
    @classmethod
    def _opt_tz_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "freshness_timestamp_utc") if value is not None else None

    @field_validator("resumed_at_utc")
    @classmethod
    def _req_tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "resumed_at_utc")

    @model_validator(mode="after")
    def _coherent_flags(self) -> "ApprovalFreshnessCheckResult":
        if self.is_fresh and self.requires_reassessment:
            raise ValueError("is_fresh=True cannot coexist with requires_reassessment=True.")
        if not self.is_fresh and not self.requires_reassessment:
            raise ValueError("is_fresh=False must set requires_reassessment=True.")
        return self


class HumanApprovalPayload(_StrictModel):
    """Frozen review snapshot emitted by LangGraph ``interrupt(payload)``."""

    workflow_id: str = Field(min_length=1, max_length=128)
    optimization_id: str = Field(min_length=1, max_length=128)
    pipeline_status: OrchestratedPipelineStatus
    as_of_timestamp_utc: Optional[datetime] = None
    paused_at_utc: datetime
    max_approval_pause_minutes: int = Field(ge=0)
    assignable_emergency_ids: List[str] = Field(default_factory=list)
    proposed_assignments: List[PatientAssignment] = Field(default_factory=list)
    unassigned_patients: List[UnassignedPatient] = Field(default_factory=list)
    restricted_hospital_ids: List[str] = Field(default_factory=list)
    conflict_summary: Optional[Dict[str, Any]] = None
    escalation_summary: Optional[Dict[str, Any]] = None
    advisory_phase4_rankings: List[Phase4AdvisoryRankingSummary] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    instructions: str = (
        "Human review required. Supply reviewer_id, decision, approved_emergency_ids, "
        "reviewer_note, and decided_at_utc (UTC) to resume. Freshness will be re-checked "
        "upon resume; stale availability triggers mandatory reassessment."
    )
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    llm_used_for_clinical_decisions: Literal[False] = False

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _opt_tz(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None

    @field_validator("paused_at_utc")
    @classmethod
    def _req_tz(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "paused_at_utc")


class OrchestratedDispatchReport(_StrictModel):
    """Final validated Phase 6 LangGraph orchestration report & audit envelope."""

    schema_version: str = SCHEMA_VERSION
    workflow_id: str = Field(min_length=1, max_length=128)
    optimization_id: str = Field(min_length=1, max_length=128)
    pipeline_status: OrchestratedPipelineStatus
    source_pipeline_status: Optional[OrchestratedPipelineStatus] = None
    generated_at_utc: datetime
    as_of_timestamp_utc: Optional[datetime] = None
    total_submitted_requests: int = Field(ge=0)
    valid_request_count: int = Field(ge=0)
    rejected_request_count: int = Field(ge=0)
    assigned_count: int = Field(ge=0)
    approved_count: int = Field(ge=0)
    unassigned_count: int = Field(ge=0)
    escalation_required: bool
    reassessment_required: bool = False
    reassessment_count: int = Field(default=0, ge=0)
    rejected_requests: List[RejectedBatchRequest] = Field(default_factory=list)
    final_assignments: List[PatientAssignment] = Field(default_factory=list)
    approved_emergency_ids: List[str] = Field(default_factory=list)
    unassigned_patients: List[UnassignedPatient] = Field(default_factory=list)
    optimization_request: Optional[OptimizationRequest] = None
    constraint_report: Optional[ResourceConstraintReport] = None
    optimization_result: Optional[OptimizationResult] = None
    conflict_report: Optional[ResourceConflictReport] = None
    escalation_report: Optional[EscalationReport] = None
    per_patient_dispatch_summaries: List[Phase4AdvisoryRankingSummary] = Field(default_factory=list)
    provenance: Optional[DataProvenance] = None
    freshness: Optional[DataFreshnessInfo] = None
    approval_freshness_check: Optional[ApprovalFreshnessCheckResult] = None
    human_decision: Optional[HumanApprovalDecision] = None
    node_audit_log: List[NodeAuditEntry] = Field(default_factory=list)
    errors: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    llm_used_for_clinical_decisions: Literal[False] = False

    @field_validator("generated_at_utc")
    @classmethod
    def _tz_gen(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "generated_at_utc")

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _tz_as_of(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None

    @model_validator(mode="after")
    def _enforce_approval_invariants(self) -> "OrchestratedDispatchReport":
        if self.pipeline_status in (
            "APPROVED_FOR_MANUAL_DISPATCH",
            "PARTIALLY_APPROVED_FOR_MANUAL_DISPATCH",
        ):
            if self.human_decision is None:
                raise ValueError(
                    f"pipeline_status='{self.pipeline_status}' requires a validated human_decision."
                )
            if self.approval_freshness_check is None or not self.approval_freshness_check.is_fresh:
                raise ValueError(
                    f"pipeline_status='{self.pipeline_status}' cannot be issued with missing "
                    "or stale approval_freshness_check."
                )
            if self.reassessment_required:
                raise ValueError(
                    f"pipeline_status='{self.pipeline_status}' cannot have reassessment_required=True."
                )
            if self.approved_count == 0 or not self.approved_emergency_ids:
                raise ValueError(
                    f"pipeline_status='{self.pipeline_status}' requires at least one approved emergency."
                )
        if self.approved_count != len(self.approved_emergency_ids):
            raise ValueError(
                "approved_count must match len(approved_emergency_ids)."
            )
        return self


def check_approval_resume_freshness(
    as_of_timestamp_utc: Optional[datetime],
    paused_at_utc: Optional[datetime],
    resumed_at_utc: datetime,
    max_approval_pause_minutes: int = DEFAULT_MAX_APPROVAL_PAUSE_MINUTES,
    max_data_age_minutes: Optional[int] = None,
<<<<<<< HEAD
    enforce_data_age: bool = True,
=======
>>>>>>> origin/integration
) -> ApprovalFreshnessCheckResult:
    """Validate freshness when a workflow paused at ``human_approval`` resumes.

    If hospital data or pause duration exceeds the configured window (or clocks
    regress / timestamps are missing), returns ``is_fresh=False`` and
    ``requires_reassessment=True`` so stale availability can never be approved.
    """
    if max_approval_pause_minutes < 0:
        raise ValueError("max_approval_pause_minutes must be >= 0.")
    eff_max_data_age = (
        max_approval_pause_minutes if max_data_age_minutes is None else max_data_age_minutes
    )
    if eff_max_data_age < 0:
        raise ValueError("max_data_age_minutes must be >= 0.")

    resumed_utc = _ensure_utc(resumed_at_utc, "resumed_at_utc")

    if as_of_timestamp_utc is None or paused_at_utc is None:
        return ApprovalFreshnessCheckResult(
            is_fresh=False,
            requires_reassessment=True,
            as_of_timestamp_utc=as_of_timestamp_utc,
            paused_at_utc=paused_at_utc,
            resumed_at_utc=resumed_utc,
            max_approval_pause_minutes=max_approval_pause_minutes,
            max_data_age_minutes=eff_max_data_age,
            reason_code="MISSING_TIMESTAMP",
            detail=(
                "Missing as_of_timestamp_utc or paused_at_utc on resume; "
                "reassessment required before human approval."
            ),
        )

    as_of_utc = _ensure_utc(as_of_timestamp_utc, "as_of_timestamp_utc")
    paused_utc = _ensure_utc(paused_at_utc, "paused_at_utc")

    if resumed_utc < paused_utc:
        return ApprovalFreshnessCheckResult(
            is_fresh=False,
            requires_reassessment=True,
            as_of_timestamp_utc=as_of_utc,
            paused_at_utc=paused_utc,
            resumed_at_utc=resumed_utc,
            max_approval_pause_minutes=max_approval_pause_minutes,
            max_data_age_minutes=eff_max_data_age,
            reason_code="CLOCK_REGRESSION_DETECTED",
            detail=(
                f"resumed_at_utc ({resumed_utc.isoformat()}) precedes paused_at_utc "
                f"({paused_utc.isoformat()}); reassessment required."
            ),
        )

    if resumed_utc < as_of_utc:
        return ApprovalFreshnessCheckResult(
            is_fresh=False,
            requires_reassessment=True,
            as_of_timestamp_utc=as_of_utc,
            paused_at_utc=paused_utc,
            resumed_at_utc=resumed_utc,
            max_approval_pause_minutes=max_approval_pause_minutes,
            max_data_age_minutes=eff_max_data_age,
            reason_code="CLOCK_REGRESSION_DETECTED",
            detail=(
                f"resumed_at_utc ({resumed_utc.isoformat()}) precedes as_of_timestamp_utc "
                f"({as_of_utc.isoformat()}); reassessment required."
            ),
        )

    pause_min = round((resumed_utc - paused_utc).total_seconds() / 60.0, 4)
    data_age_min = round((resumed_utc - as_of_utc).total_seconds() / 60.0, 4)

    if pause_min > float(max_approval_pause_minutes):
        return ApprovalFreshnessCheckResult(
            is_fresh=False,
            requires_reassessment=True,
            as_of_timestamp_utc=as_of_utc,
            paused_at_utc=paused_utc,
            resumed_at_utc=resumed_utc,
            pause_duration_minutes=pause_min,
            data_age_minutes=data_age_min,
            max_approval_pause_minutes=max_approval_pause_minutes,
            max_data_age_minutes=eff_max_data_age,
            reason_code="PAUSE_WINDOW_EXCEEDED",
            detail=(
                f"Approval pause lasted {pause_min:.2f} min (> max {max_approval_pause_minutes} min). "
                "Hospital availability may have changed; route workflow for reassessment."
            ),
        )

<<<<<<< HEAD
    if enforce_data_age and data_age_min > float(eff_max_data_age):
=======
    if data_age_min > float(eff_max_data_age):
>>>>>>> origin/integration
        return ApprovalFreshnessCheckResult(
            is_fresh=False,
            requires_reassessment=True,
            as_of_timestamp_utc=as_of_utc,
            paused_at_utc=paused_utc,
            resumed_at_utc=resumed_utc,
            pause_duration_minutes=pause_min,
            data_age_minutes=data_age_min,
            max_approval_pause_minutes=max_approval_pause_minutes,
            max_data_age_minutes=eff_max_data_age,
            reason_code="DATA_AGE_EXCEEDED",
            detail=(
                f"Hospital resource snapshot is {data_age_min:.2f} min old "
                f"(> max {eff_max_data_age} min). Route workflow for reassessment."
            ),
        )

<<<<<<< HEAD
    detail_msg = (
        f"Data age {data_age_min:.2f} min and pause {pause_min:.2f} min remain within limits."
        if enforce_data_age
        else (
            f"Pause {pause_min:.2f} min is within max {max_approval_pause_minutes} min. "
            f"Historical synthetic snapshot age ({data_age_min:.2f} min) is exempt while "
            "live hospital data age remains strictly enforced."
        )
    )
=======
>>>>>>> origin/integration
    return ApprovalFreshnessCheckResult(
        is_fresh=True,
        requires_reassessment=False,
        as_of_timestamp_utc=as_of_utc,
        paused_at_utc=paused_utc,
        resumed_at_utc=resumed_utc,
        pause_duration_minutes=pause_min,
        data_age_minutes=data_age_min,
        max_approval_pause_minutes=max_approval_pause_minutes,
        max_data_age_minutes=eff_max_data_age,
        reason_code="FRESH",
<<<<<<< HEAD
        detail=detail_msg,
=======
        detail=(
            f"Data age {data_age_min:.2f} min and pause {pause_min:.2f} min remain within limits."
        ),
>>>>>>> origin/integration
    )


def validate_human_decision_against_assignments(
    decision: HumanApprovalDecision,
    assignable_emergency_ids: Sequence[str],
    freshness_check: ApprovalFreshnessCheckResult,
    paused_at_utc: datetime,
) -> None:
    """Validate a human decision against assignable solver outputs and data freshness."""
    if not isinstance(decision, HumanApprovalDecision):
        raise InvalidHumanApprovalError(
            f"Expected HumanApprovalDecision, got {type(decision).__name__}."
        )
    if not isinstance(freshness_check, ApprovalFreshnessCheckResult):
        raise InvalidHumanApprovalError(
            f"Expected ApprovalFreshnessCheckResult, got {type(freshness_check).__name__}."
        )

    paused_utc = _ensure_utc(paused_at_utc, "paused_at_utc")
    if decision.decided_at_utc < paused_utc:
        raise InvalidHumanApprovalError(
            f"decided_at_utc ({decision.decided_at_utc.isoformat()}) cannot precede "
            f"paused_at_utc ({paused_utc.isoformat()})."
        )

    assignable_set = set(assignable_emergency_ids)
    approved_set = set(decision.approved_emergency_ids)

    # Stale data strictly blocks ANY approval decision (REJECTED / ESCALATED_EXTERNAL remain allowed).
    if decision.decision in (
        HumanApprovalDecisionType.APPROVED,
        HumanApprovalDecisionType.PARTIALLY_APPROVED,
    ):
        if not freshness_check.is_fresh:
            raise StaleApprovalDataError(
                f"Cannot approve outdated hospital availability ({freshness_check.reason_code}): "
                f"{freshness_check.detail}"
            )
        if not assignable_set:
            raise InvalidHumanApprovalError(
                "Zero emergencies have valid solver assignments; approval is forbidden."
            )
        unknown_or_unassigned = sorted(approved_set - assignable_set)
        if unknown_or_unassigned:
            raise InvalidHumanApprovalError(
                "approved_emergency_ids contains unassigned, incompatible, or unknown "
                f"emergency IDs: {unknown_or_unassigned}."
            )
        if decision.decision == HumanApprovalDecisionType.APPROVED and approved_set != assignable_set:
            raise InvalidHumanApprovalError(
                "decision='APPROVED' must include every assignable emergency_id. "
                "Use 'PARTIALLY_APPROVED' to approve a strict subset."
            )
        if (
            decision.decision == HumanApprovalDecisionType.PARTIALLY_APPROVED
            and not (0 < len(approved_set) < len(assignable_set))
        ):
            raise InvalidHumanApprovalError(
                "decision='PARTIALLY_APPROVED' must approve a strict non-empty subset "
                "of assignable emergency IDs."
            )


class MediFlowWorkflowState(TypedDict, total=False):
    """JSON-serializable LangGraph shared state across all eight MediFlow nodes."""

    # Identity & execution configuration
    schema_version: str
    workflow_id: str
    optimization_id: str
    as_of_timestamp_utc: Optional[str]
    generated_at_utc: Optional[str]
    report_source_path: Optional[str]
    optimization_objective: str
    max_optimization_time_seconds: float
    max_report_age_minutes: int
    max_resource_staleness_minutes: int
    max_approval_pause_minutes: int
    include_phase4_ranking_context: bool

    # Stage 1: Emergency Intelligence
    raw_requests: List[Dict[str, Any]]
    validated_requests: List[Dict[str, Any]]
    rejected_requests: List[Dict[str, Any]]

    # Stage 2: Hospital Intelligence
    hospital_intelligence_report: Optional[Dict[str, Any]]
    freshness: Optional[Dict[str, Any]]
    provenance: Optional[Dict[str, Any]]

    # Stage 3: Intelligent Dispatch (Phase 4 -> Phase 5 OptimizationRequest + optional advisory ranking)
    optimization_request: Optional[Dict[str, Any]]
    per_patient_dispatch_summaries: List[Dict[str, Any]]

    # Stage 4: Resource Optimization (CP-SAT)
    constraint_report: Optional[Dict[str, Any]]
    optimization_result: Optional[Dict[str, Any]]

    # Stage 5: Resource Conflict Analysis
    conflict_report: Optional[Dict[str, Any]]

    # Stage 6: Escalation
    escalation_report: Optional[Dict[str, Any]]

    # Stage 7: Human Approval (LangGraph interrupt / resume)
    human_approval_required: bool
    human_approval_payload: Optional[Dict[str, Any]]
    paused_at_utc: Optional[str]
    human_decision: Optional[Dict[str, Any]]
    approval_freshness_check: Optional[Dict[str, Any]]
    reassessment_required: bool
    reassessment_count: int

    # Stage 8: Final Recommendation
    final_recommendation: Optional[Dict[str, Any]]

    # Cross-cutting status, reducers & locked safety flags
    pipeline_status: OrchestratedPipelineStatus
    error_stage: Optional[str]
    errors: Annotated[List[Dict[str, Any]], operator.add]
    warnings: Annotated[List[str], operator.add]
    node_audit_log: Annotated[List[Dict[str, Any]], operator.add]
    automatic_dispatch_performed: bool
    requires_human_approval: bool
    bed_reserved: bool
    ambulance_dispatched: bool
    forecast_used_as_capacity: bool
    is_synthetic_data: bool
    is_live_hospital_data: bool
    llm_used_for_clinical_decisions: bool


def build_initial_workflow_state(
    workflow_id: str,
    optimization_id: str,
    raw_requests: Sequence[Mapping[str, Any]],
    as_of_timestamp_utc: Optional[datetime] = None,
    report_source_path: Optional[str] = None,
    optimization_objective: OptimizationObjective = OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
    max_optimization_time_seconds: float = 10.0,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    max_approval_pause_minutes: int = DEFAULT_MAX_APPROVAL_PAUSE_MINUTES,
    include_phase4_ranking_context: bool = True,
) -> MediFlowWorkflowState:
    """Construct a clean, JSON-serializable initial state for LangGraph execution."""
    if not workflow_id or not workflow_id.strip():
        raise WorkflowStateError("workflow_id must be a non-empty string.")
    if not optimization_id or not optimization_id.strip():
        raise WorkflowStateError("optimization_id must be a non-empty string.")
    if max_optimization_time_seconds <= 0:
        raise WorkflowStateError("max_optimization_time_seconds must be > 0.")
    if max_report_age_minutes < 0 or max_resource_staleness_minutes < 0 or max_approval_pause_minutes < 0:
        raise WorkflowStateError("Freshness and pause windows must be >= 0 minutes.")

    as_of_iso = (
        _ensure_utc(as_of_timestamp_utc, "as_of_timestamp_utc").isoformat()
        if as_of_timestamp_utc is not None
        else None
    )

    return MediFlowWorkflowState(
        schema_version=SCHEMA_VERSION,
        workflow_id=workflow_id.strip(),
        optimization_id=optimization_id.strip(),
        as_of_timestamp_utc=as_of_iso,
        generated_at_utc=None,
        report_source_path=report_source_path,
        optimization_objective=optimization_objective.value,
        max_optimization_time_seconds=float(max_optimization_time_seconds),
        max_report_age_minutes=int(max_report_age_minutes),
        max_resource_staleness_minutes=int(max_resource_staleness_minutes),
        max_approval_pause_minutes=int(max_approval_pause_minutes),
        include_phase4_ranking_context=bool(include_phase4_ranking_context),
        raw_requests=[dict(r) for r in raw_requests],
        validated_requests=[],
        rejected_requests=[],
        hospital_intelligence_report=None,
        freshness=None,
        provenance=None,
        optimization_request=None,
        per_patient_dispatch_summaries=[],
        constraint_report=None,
        optimization_result=None,
        conflict_report=None,
        escalation_report=None,
        human_approval_required=True,
        human_approval_payload=None,
        paused_at_utc=None,
        human_decision=None,
        approval_freshness_check=None,
        reassessment_required=False,
        reassessment_count=0,
        final_recommendation=None,
        pipeline_status="INITIALIZED",
        error_stage=None,
        errors=[],
        warnings=[
            "SYNTHETIC_DEMONSTRATION_DATA_ONLY: All hospital records, resources, coordinates, and forecasts are simulated — NOT live hospital availability.",
            "HUMAN_APPROVAL_REQUIRED: Workflow never allocates patients, reserves beds, or dispatches ambulances automatically.",
            "NO_FORECAST_USED_AS_CAPACITY: Forecasted occupancy/demand (forecast_t_plus_3h) is strictly excluded from available capacity.",
        ],
        node_audit_log=[],
        automatic_dispatch_performed=False,
        requires_human_approval=True,
        bed_reserved=False,
        ambulance_dispatched=False,
        forecast_used_as_capacity=False,
        is_synthetic_data=True,
        is_live_hospital_data=False,
        llm_used_for_clinical_decisions=False,
    )


__all__ = [
    "ApprovalFreshnessCheckResult",
    "DEFAULT_MAX_APPROVAL_PAUSE_MINUTES",
    "HumanApprovalDecision",
    "HumanApprovalDecisionType",
    "HumanApprovalPayload",
    "InvalidHumanApprovalError",
    "MediFlowWorkflowState",
    "NodeAuditEntry",
    "OrchestratedDispatchReport",
    "OrchestratedPipelineStatus",
    "Phase4AdvisoryRankingSummary",
    "SCHEMA_VERSION",
    "StaleApprovalDataError",
    "UnauthorizedReviewerError",
    "WorkflowStateError",
    "build_initial_workflow_state",
    "check_approval_resume_freshness",
    "validate_human_decision_against_assignments",
]
