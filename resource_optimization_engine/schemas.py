"""Pydantic v2 schemas for MediFlow Phase 5: Multi-Patient Resource Optimization Engine.

Architecture note:
- Phase 4 handles single-patient hospital recommendations.
- Phase 5 models simultaneous multi-patient assignment under shared hospital
  resource capacities (beds, ventilators, doctors, nurses, emergency teams,
  and specialists) using Google OR-Tools CP-SAT in a subsequent step.

Safety & interoperability invariants:
- Reuses exact Phase 3 / Phase 4 enum values for specialties, bed types,
  severity levels, and operating statuses (zero invented clinical fields).
- Severity MUST be clinician-confirmed; LLMs/agents cannot assign severity or
  diagnose patients.
- ``Completely Unavailable`` hospitals MUST have ``dispatch_capacity_factor=0.0``
  and zero allocatable resources.
- ``Temporarily Limited`` hospitals MUST enforce ``dispatch_capacity_factor <= 0.50``.
- Results are decision-support recommendations ONLY:
  ``automatic_dispatch_performed=False``, ``requires_human_approval=True``,
  ``bed_reserved=False``, ``ambulance_dispatched=False``.
- Step 5.1 defines schemas ONLY — no OR-Tools solver logic is implemented here.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from intelligent_dispatch_agent.schemas import (
    AdditionalResourceRequirements,
    BedType,
    SeverityLevel,
    SeveritySource,
    SpecialtyName,
)

SCHEMA_VERSION = "1.0.0"

_DISALLOWED_CLINICIAN_IDS = frozenset({
    "llm", "ai", "agent", "bot", "chatbot", "model", "gpt", "gemini",
    "claude", "auto", "automated", "system", "unknown", "none", "null", "n/a", "na",
})

OperatingStatus = Literal["Operational", "Temporarily Limited", "Completely Unavailable"]


class OptimizationObjective(str, Enum):
    """Supported optimization objectives for the CP-SAT solver."""

    MINIMIZE_TOTAL_COST = "minimize_total_cost"
    MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST = "maximize_assigned_then_minimize_cost"
    PRIORITY_WEIGHTED_MINIMIZE_COST = "priority_weighted_minimize_cost"


class OptimizationStatus(str, Enum):
    """High-level status of an optimization run."""

    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"
    NO_COMPATIBLE_ASSIGNMENTS = "NO_COMPATIBLE_ASSIGNMENTS"
    STALE_DATA_REJECTED = "STALE_DATA_REJECTED"
    INVALID_REQUEST = "INVALID_REQUEST"
    SOLVER_TIMEOUT = "SOLVER_TIMEOUT"
    SOLVER_ERROR = "SOLVER_ERROR"


class SolverStatus(str, Enum):
    """Normalized OR-Tools CP-SAT solver status values."""

    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"
    MODEL_INVALID = "MODEL_INVALID"
    UNKNOWN = "UNKNOWN"
    NOT_RUN = "NOT_RUN"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(
            f"{field_name} must be timezone-aware (e.g., '2025-06-29T20:00:00Z' or '+05:30')."
        )
    return value.astimezone(timezone.utc)


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string.")
    return stripped


class SpecialistAvailability(_StrictModel):
    """Exact on-duty specialist counts mirroring Phase 3 resource columns."""

    cardiologists_on_duty: int = Field(default=0, ge=0)
    neurologists_on_duty: int = Field(default=0, ge=0)
    orthopaedic_specialists_on_duty: int = Field(default=0, ge=0)
    trauma_specialists_on_duty: int = Field(default=0, ge=0)


class HospitalTravelCost(_StrictModel):
    """Per-hospital distance / travel cost for an optimization patient."""

    hospital_id: str = Field(min_length=1, max_length=64)
    distance_km: float = Field(ge=0.0)
    travel_time_minutes: Optional[float] = Field(default=None, ge=0.0)
    is_straight_line_distance: bool = True
    is_road_travel_time: bool = False
    travel_cost: float = Field(
        ge=0.0,
        description="Non-negative scalar cost used in the CP-SAT objective (e.g., km or verified minutes).",
    )

    @field_validator("hospital_id")
    @classmethod
    def _non_empty_hid(cls, value: str) -> str:
        return _require_non_empty(value, "hospital_id")

    @field_validator("distance_km", "travel_cost")
    @classmethod
    def _finite_nonneg(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Distance and travel_cost must be finite numbers.")
        return float(value)

    @field_validator("travel_time_minutes")
    @classmethod
    def _finite_optional_time(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("travel_time_minutes must be finite when provided.")
        return value

    @model_validator(mode="after")
    def _check_travel_time_flag(self) -> "HospitalTravelCost":
        if self.is_road_travel_time and self.travel_time_minutes is None:
            raise ValueError("is_road_travel_time=True requires travel_time_minutes to be set.")
        return self


class OptimizationPatient(_StrictModel):
    """Single emergency patient participating in a multi-patient optimization batch."""

    patient_id: str = Field(min_length=1, max_length=128)
    emergency_id: str = Field(min_length=1, max_length=128)
    clinician_confirmed_severity: SeverityLevel
    severity_source: SeveritySource = SeveritySource.CLINICIAN_CONFIRMED
    confirmed_by_clinician_id: str = Field(min_length=1, max_length=128)
    llm_determined_severity: Literal[False] = False
    llm_diagnosed: Literal[False] = False
    required_specialty: SpecialtyName
    additional_required_specialties: List[SpecialtyName] = Field(default_factory=list)
    required_bed_type: BedType
    requires_icu: bool = False
    requires_ventilator: bool = False
    additional_resource_requirements: AdditionalResourceRequirements = Field(
        default_factory=AdditionalResourceRequirements
    )
    compatible_hospital_ids: List[str] = Field(default_factory=list)
    hospital_travel_costs: List[HospitalTravelCost] = Field(default_factory=list)

    @field_validator("patient_id", "emergency_id", "confirmed_by_clinician_id")
    @classmethod
    def _non_empty_ids(cls, value: str) -> str:
        return _require_non_empty(value, "identifier")

    @field_validator("confirmed_by_clinician_id")
    @classmethod
    def _reject_ai_clinician(cls, value: str) -> str:
        if value.strip().lower() in _DISALLOWED_CLINICIAN_IDS:
            raise ValueError(
                f"confirmed_by_clinician_id '{value}' is not a valid human clinician identifier."
            )
        return value

    @field_validator("compatible_hospital_ids")
    @classmethod
    def _dedup_hospital_ids(cls, value: List[str]) -> List[str]:
        cleaned = [_require_non_empty(hid, "compatible_hospital_ids") for hid in value]
        return list(dict.fromkeys(cleaned))

    @field_validator("additional_required_specialties")
    @classmethod
    def _dedup_specialties(cls, value: List[SpecialtyName]) -> List[SpecialtyName]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _validate_patient_consistency(self) -> "OptimizationPatient":
        if self.required_specialty in self.additional_required_specialties:
            raise ValueError(
                f"required_specialty '{self.required_specialty.value}' must not be repeated in additional_required_specialties."
            )
        if self.required_bed_type == BedType.ICU and not self.requires_icu:
            raise ValueError("required_bed_type='icu' requires requires_icu=True.")
        if self.requires_icu and self.required_bed_type == BedType.GENERAL:
            raise ValueError("requires_icu=True conflicts with required_bed_type='general'.")

        cost_ids = [c.hospital_id for c in self.hospital_travel_costs]
        if len(cost_ids) != len(set(cost_ids)):
            raise ValueError("Duplicate hospital_id entries in hospital_travel_costs.")
        non_compat_costs = set(cost_ids) - set(self.compatible_hospital_ids)
        if non_compat_costs:
            raise ValueError(
                f"hospital_travel_costs includes hospitals not in compatible_hospital_ids: "
                f"{sorted(non_compat_costs)}"
            )
        return self

    @property
    def all_required_specialties(self) -> List[SpecialtyName]:
        return [self.required_specialty, *self.additional_required_specialties]

    def travel_cost_map(self) -> Dict[str, HospitalTravelCost]:
        return {c.hospital_id: c for c in self.hospital_travel_costs}


class OptimizationHospital(_StrictModel):
    """Shared hospital resource capacities participating in a multi-patient optimization."""

    hospital_id: str = Field(min_length=1, max_length=64)
    operating_status: OperatingStatus
    available_general_beds: int = Field(ge=0)
    available_icu_beds: int = Field(ge=0)
    available_emergency_beds: int = Field(ge=0)
    available_ventilators: int = Field(ge=0)
    available_doctors: int = Field(ge=0)
    available_nurses: int = Field(ge=0)
    available_emergency_teams: int = Field(ge=0)
    available_specialists: SpecialistAvailability = Field(default_factory=SpecialistAvailability)
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    resource_timestamp_utc: datetime
    is_synthetic: bool = True
    is_live_hospital_data: bool = False
    is_confirmed_live_availability: bool = False
    data_source: str = "synthetic_simulator"
    forecast_used_as_capacity: Literal[False] = False

    @field_validator("hospital_id", "data_source")
    @classmethod
    def _non_empty_strings(cls, value: str) -> str:
        return _require_non_empty(value, "string_field")

    @field_validator("resource_timestamp_utc")
    @classmethod
    def _tz_aware_resource_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "resource_timestamp_utc")

    @model_validator(mode="after")
    def _enforce_operating_status_and_provenance(self) -> "OptimizationHospital":
        if self.is_synthetic and (self.is_live_hospital_data or self.is_confirmed_live_availability):
            raise ValueError(
                f"Hospital {self.hospital_id} cannot be both is_synthetic=True and live confirmed data."
            )
        if self.operating_status == "Completely Unavailable":
            if self.dispatch_capacity_factor != 0.0:
                raise ValueError(
                    f"Completely Unavailable hospital {self.hospital_id} must have dispatch_capacity_factor=0.0."
                )
            alloc_total = (
                self.available_general_beds
                + self.available_icu_beds
                + self.available_emergency_beds
                + self.available_ventilators
                + self.available_doctors
                + self.available_nurses
                + self.available_emergency_teams
                + self.available_specialists.cardiologists_on_duty
                + self.available_specialists.neurologists_on_duty
                + self.available_specialists.orthopaedic_specialists_on_duty
                + self.available_specialists.trauma_specialists_on_duty
            )
            if alloc_total != 0:
                raise ValueError(
                    f"Completely Unavailable hospital {self.hospital_id} must have zero allocatable resources."
                )
        elif self.operating_status == "Temporarily Limited":
            if self.dispatch_capacity_factor > 0.50:
                raise ValueError(
                    f"Temporarily Limited hospital {self.hospital_id} must enforce dispatch_capacity_factor <= 0.50."
                )
        return self


class OptimizationRequest(_StrictModel):
    """Input batch request for simultaneous multi-patient optimization."""

    schema_version: str = SCHEMA_VERSION
    optimization_id: str = Field(min_length=1, max_length=128)
    patients: List[OptimizationPatient] = Field(min_length=1)
    hospitals: List[OptimizationHospital] = Field(min_length=1)
    optimization_objective: OptimizationObjective = (
        OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST
    )
    request_timestamp_utc: datetime
    max_optimization_time_seconds: float = Field(default=10.0, gt=0.0, le=300.0)
    max_resource_staleness_minutes: int = Field(default=0, ge=0)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("optimization_id")
    @classmethod
    def _non_empty_opt_id(cls, value: str) -> str:
        return _require_non_empty(value, "optimization_id")

    @field_validator("request_timestamp_utc")
    @classmethod
    def _tz_aware_req_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "request_timestamp_utc")

    @field_validator("max_optimization_time_seconds")
    @classmethod
    def _finite_time_limit(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("max_optimization_time_seconds must be finite.")
        return float(value)

    @model_validator(mode="after")
    def _validate_batch_integrity(self) -> "OptimizationRequest":
        # Unique emergency_ids across batch.
        eids = [p.emergency_id for p in self.patients]
        if len(eids) != len(set(eids)):
            raise ValueError("Duplicate emergency_id found in OptimizationRequest.patients.")

        # Unique hospital_ids across batch.
        hids = [h.hospital_id for h in self.hospitals]
        if len(hids) != len(set(hids)):
            raise ValueError("Duplicate hospital_id found in OptimizationRequest.hospitals.")
        hospital_map = {h.hospital_id: h for h in self.hospitals}

        # Every compatible hospital referenced by a patient must exist and not be Completely Unavailable.
        for patient in self.patients:
            for hid in patient.compatible_hospital_ids:
                if hid not in hospital_map:
                    raise ValueError(
                        f"Patient '{patient.emergency_id}' references unknown hospital '{hid}'."
                    )
                if hospital_map[hid].operating_status == "Completely Unavailable":
                    raise ValueError(
                        f"Patient '{patient.emergency_id}' lists Completely Unavailable hospital '{hid}' as compatible."
                    )
        return self


class PatientAssignment(_StrictModel):
    """Proposed assignment of one patient to one hospital (requires human approval)."""

    patient_id: str
    emergency_id: str
    assigned_hospital_id: str
    operating_status: Literal["Operational", "Temporarily Limited"]
    required_bed_type: BedType
    uses_icu: bool
    uses_ventilator: bool
    distance_km: float = Field(ge=0.0)
    travel_time_minutes: Optional[float] = Field(default=None, ge=0.0)
    travel_cost: float = Field(ge=0.0)
    is_straight_line_distance: bool = True
    assignment_notes: List[str] = Field(default_factory=list)


class UnassignedPatient(_StrictModel):
    """Patient who could not be feasibly assigned under shared constraints."""

    patient_id: str
    emergency_id: str
    clinician_confirmed_severity: SeverityLevel
    reasons: List[str] = Field(min_length=1)
    escalation_required: Literal[True] = True


class ResourceUtilization(_StrictModel):
    """Used vs. available count for a single shared hospital resource."""

    available: int = Field(ge=0)
    allocated: int = Field(ge=0)
    remaining: int = Field(ge=0)
    utilization_ratio: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_accounting(self) -> "ResourceUtilization":
        if self.allocated > self.available:
            raise ValueError(
                f"Over-allocation detected: allocated ({self.allocated}) > available ({self.available})."
            )
        if self.available - self.allocated != self.remaining:
            raise ValueError(
                f"Remaining count mismatch: {self.available} - {self.allocated} != {self.remaining}."
            )
        return self


class HospitalResourceUtilization(_StrictModel):
    """Post-optimization resource accounting for one hospital."""

    hospital_id: str
    operating_status: OperatingStatus
    assigned_patient_count: int = Field(ge=0)
    general_beds: ResourceUtilization
    icu_beds: ResourceUtilization
    emergency_beds: ResourceUtilization
    ventilators: ResourceUtilization
    doctors: ResourceUtilization
    nurses: ResourceUtilization
    emergency_teams: ResourceUtilization
    cardiologists: ResourceUtilization
    neurologists: ResourceUtilization
    orthopaedic_specialists: ResourceUtilization
    trauma_specialists: ResourceUtilization


class ConstraintValidationSummary(_StrictModel):
    """Post-solve verification summary confirming hard constraints were respected."""

    all_constraints_satisfied: bool
    no_over_allocation: bool
    only_compatible_assignments: bool
    no_unavailable_hospital_assignments: bool
    limited_capacity_restrictions_respected: bool
    no_duplicate_patient_assignments: bool
    violations: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_summary_consistency(self) -> "ConstraintValidationSummary":
        if self.violations and self.all_constraints_satisfied:
            raise ValueError(
                "all_constraints_satisfied cannot be True when violations are non-empty."
            )
        if self.all_constraints_satisfied and not (
            self.no_over_allocation
            and self.only_compatible_assignments
            and self.no_unavailable_hospital_assignments
            and self.limited_capacity_restrictions_respected
            and self.no_duplicate_patient_assignments
        ):
            raise ValueError(
                "all_constraints_satisfied cannot be True when any constraint check flag is False."
            )
        return self


class OptimizationResult(_StrictModel):
    """Structured output of a multi-patient OR-Tools CP-SAT optimization run."""

    schema_version: str = SCHEMA_VERSION
    optimization_id: str
    optimization_status: OptimizationStatus
    solver_status: SolverStatus
    objective_value: Optional[float] = None
    patient_assignments: List[PatientAssignment] = Field(default_factory=list)
    unassigned_patients: List[UnassignedPatient] = Field(default_factory=list)
    hospital_resource_utilization: List[HospitalResourceUtilization] = Field(default_factory=list)
    constraint_validation_summary: ConstraintValidationSummary
    warnings: List[str] = Field(default_factory=list)
    generated_timestamp_utc: datetime
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False

    @field_validator("generated_timestamp_utc")
    @classmethod
    def _tz_aware_gen_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "generated_timestamp_utc")

    @model_validator(mode="after")
    def _enforce_assignment_invariants(self) -> "OptimizationResult":
        assigned_eids = [a.emergency_id for a in self.patient_assignments]
        unassigned_eids = [u.emergency_id for u in self.unassigned_patients]
        if len(assigned_eids) != len(set(assigned_eids)):
            raise ValueError("Duplicate emergency_id in patient_assignments.")
        if len(unassigned_eids) != len(set(unassigned_eids)):
            raise ValueError("Duplicate emergency_id in unassigned_patients.")
        overlap = set(assigned_eids) & set(unassigned_eids)
        if overlap:
            raise ValueError(
                f"Patient(s) cannot be both assigned and unassigned: {sorted(overlap)}"
            )
        if self.constraint_validation_summary.violations and self.constraint_validation_summary.all_constraints_satisfied:
            raise ValueError(
                "all_constraints_satisfied cannot be True when violations are non-empty."
            )
        return self
