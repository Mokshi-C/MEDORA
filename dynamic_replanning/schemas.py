"""Phase 7: Dynamic Replanning Pydantic Schemas & Safety Invariants.

Zero WebSocket, database, FastAPI, or React dependencies (owned by Member 2).
All models are strictly validated, immutable, and JSON-serializable.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from resource_optimization_engine.conflict_handler import ResourceConflictReport
from resource_optimization_engine.escalation import EscalationReport
from resource_optimization_engine.resource_constraints import ResourceConstraintReport
from resource_optimization_engine.schemas import OptimizationRequest, OptimizationResult

SCHEMA_VERSION = "1.0.0"

DeltaDirection = Literal["INCREASED", "DECREASED", "UNCHANGED"]

ReplanningStatus = Literal[
    "REOPTIMIZED_PENDING_HUMAN_APPROVAL",
    "NO_REOPTIMIZATION_NEEDED",
    "DUPLICATE_EVENT_IGNORED",
    "STALE_DATA_REJECTED",
    "MAX_REPLANNING_CYCLES_EXCEEDED",
    "COMPONENT_FAILURE_ESCALATED",
]


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value.astimezone(timezone.utc)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ReplanningEventType(str, Enum):
    """Structured event types that can trigger reassessment (Step 7.1)."""

    GENERAL_BEDS_CHANGED = "GENERAL_BEDS_CHANGED"
    ICU_CAPACITY_CHANGED = "ICU_CAPACITY_CHANGED"
    VENTILATOR_AVAILABILITY_CHANGED = "VENTILATOR_AVAILABILITY_CHANGED"
    SPECIALIST_AVAILABILITY_CHANGED = "SPECIALIST_AVAILABILITY_CHANGED"
    OPERATIONAL_STATUS_CHANGED = "OPERATIONAL_STATUS_CHANGED"
    NEW_EMERGENCY_REGISTERED = "NEW_EMERGENCY_REGISTERED"
    STALE_HOSPITAL_DATA = "STALE_HOSPITAL_DATA"
    RESOURCE_CONFLICT_DETECTED = "RESOURCE_CONFLICT_DETECTED"


class ReplanningEvent(_StrictModel):
    """Structured, deduplicable change event entering the reassessment engine."""

    event_id: str = Field(min_length=1, max_length=128)
    event_type: ReplanningEventType
    occurred_at_utc: datetime
    hospital_id: Optional[str] = None
    emergency_id: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("occurred_at_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "occurred_at_utc")

    def fingerprint(self) -> str:
        """Deterministic SHA-256 content fingerprint for idempotency checks."""
        canonical = json.dumps(
            {
                "event_type": self.event_type.value,
                "occurred_at_utc": self.occurred_at_utc.isoformat(),
                "hospital_id": self.hospital_id,
                "emergency_id": self.emergency_id,
                "details": self.details,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ResourceDelta(_StrictModel):
    """Observed availability delta for one ``(hospital_id, resource_name)`` pair."""

    hospital_id: str
    resource_name: str
    previous_available: int = Field(ge=0)
    updated_available: int = Field(ge=0)
    delta: int
    direction: DeltaDirection


class StatusChange(_StrictModel):
    """Hospital operating-status transition detected between snapshots."""

    hospital_id: str
    previous_status: str
    updated_status: str


class HospitalSnapshotDiff(_StrictModel):
    """Deterministic diff comparing two validated Phase 3 hospital snapshots."""

    previous_as_of_utc: datetime
    updated_as_of_utc: datetime
    newly_unavailable_hospitals: List[str] = Field(default_factory=list)
    newly_available_hospitals: List[str] = Field(default_factory=list)
    eligibility_changed_hospitals: List[str] = Field(default_factory=list)
    status_changes: List[StatusChange] = Field(default_factory=list)
    resource_deltas: List[ResourceDelta] = Field(default_factory=list)
    has_capacity_reduction: bool = False
    has_capacity_increase: bool = False
    newly_registered_emergency_ids: List[str] = Field(default_factory=list)
    stale_data_detected: bool = False
    resource_conflict_detected: bool = False
    detected_event_types: List[ReplanningEventType] = Field(default_factory=list)

    @field_validator("previous_as_of_utc", "updated_as_of_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "snapshot_timestamp_utc")


class ReassessmentReport(_StrictModel):
    """Step 7.2 deterministic assessment determining whether reoptimization is required."""

    reassessment_id: str
    requires_reoptimization: bool
    reason_codes: List[str] = Field(default_factory=list)
    invalidated_emergency_ids: List[str] = Field(default_factory=list)
    invalidation_reasons: Dict[str, List[str]] = Field(default_factory=dict)
    diff: HospitalSnapshotDiff
    warnings: List[str] = Field(default_factory=list)


class AssignmentChangeType(str, Enum):
    """Classification of a single emergency's recommendation change across replanning."""

    UNCHANGED = "UNCHANGED"
    CHANGED_HOSPITAL = "CHANGED_HOSPITAL"
    NEWLY_ASSIGNED = "NEWLY_ASSIGNED"
    NEWLY_UNASSIGNED = "NEWLY_UNASSIGNED"


class AssignmentChange(_StrictModel):
    """Explainable per-emergency comparison between previous and updated assignments."""

    emergency_id: str
    patient_id: str
    change_type: AssignmentChangeType
    previous_hospital_id: Optional[str] = None
    updated_hospital_id: Optional[str] = None
    previous_travel_cost: Optional[float] = None
    updated_travel_cost: Optional[float] = None
    explanation: str


class EscalationPriorityChange(_StrictModel):
    """Change in escalation priority for an unassigned emergency."""

    emergency_id: str
    previous_priority: Optional[str] = None
    updated_priority: Optional[str] = None


class RecommendationChangeReport(_StrictModel):
    """Step 7.4 structured explanation comparing previous vs. updated recommendations."""

    unchanged_assignments: List[AssignmentChange] = Field(default_factory=list)
    changed_assignments: List[AssignmentChange] = Field(default_factory=list)
    newly_assigned_emergencies: List[AssignmentChange] = Field(default_factory=list)
    newly_unassigned_emergencies: List[AssignmentChange] = Field(default_factory=list)
    previous_bottlenecks: List[str] = Field(default_factory=list)
    updated_bottlenecks: List[str] = Field(default_factory=list)
    added_bottlenecks: List[str] = Field(default_factory=list)
    resolved_bottlenecks: List[str] = Field(default_factory=list)
    changed_escalation_priorities: List[EscalationPriorityChange] = Field(default_factory=list)
    human_readable_summary: str
    llm_overrode_solver: Literal[False] = False


class ReplanningVersionInfo(_StrictModel):
    """Versioning & idempotency metadata preserving lineage across replanning cycles."""

    replan_version: int = Field(ge=1)
    previous_workflow_id: Optional[str] = None
    new_workflow_id: str
    previous_optimization_id: str
    new_optimization_id: str
    trigger_event_ids: List[str] = Field(default_factory=list)
    idempotency_key: str


class ReplanningResult(_StrictModel):
    """Complete Step 7.3–7.5 replanning envelope (human review strictly required)."""

    schema_version: str = SCHEMA_VERSION
    status: ReplanningStatus
    generated_at_utc: datetime
    version_info: ReplanningVersionInfo
    events_processed: List[ReplanningEvent] = Field(default_factory=list)
    duplicate_event_ids: List[str] = Field(default_factory=list)
    reassessment: Optional[ReassessmentReport] = None
    previous_optimization_result: Optional[OptimizationResult] = None
    updated_optimization_request: Optional[OptimizationRequest] = None
    updated_constraint_report: Optional[ResourceConstraintReport] = None
    updated_optimization_result: Optional[OptimizationResult] = None
    updated_conflict_report: Optional[ResourceConflictReport] = None
    updated_escalation_report: Optional[EscalationReport] = None
    change_report: Optional[RecommendationChangeReport] = None
    warnings: List[str] = Field(default_factory=list)
    # Locked Step 7.5 safety invariants — NEVER allow autonomous action!
    requires_human_approval: Literal[True] = True
    automatic_patient_move_performed: Literal[False] = False
    automatic_bed_reservation_performed: Literal[False] = False
    automatic_ambulance_dispatch_performed: Literal[False] = False
    automatic_hospital_cancellation_performed: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    llm_override_allowed: Literal[False] = False

    @field_validator("generated_at_utc")
    @classmethod
    def _tz_utc(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "generated_at_utc")
