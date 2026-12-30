"""Phase 5 Step 5.6: Unassigned Patient Escalation & Human-in-the-Loop Audit Module.

Pure-Python module (zero OR-Tools dependency) that builds a priority-ordered
per-emergency escalation queue from existing Phase 5 reports without modifying
or duplicating ``solver.py``, ``conflict_handler.py``, ``resource_constraints.py``,
``batch_builder.py``, or ``schemas.py``.

Safety invariants:
- Only genuine human reviewers may transition escalation status; AI, LLM, and
  automated reviewer identities are strictly rejected.
- Transitions require a valid ``reviewer_id``, non-empty ``reviewer_note``,
  timezone-aware UTC timestamp (non-decreasing vs. prior event), and legal
  lifecycle state transition.
- Append-only immutable ``audit_history`` is preserved on every transition.
- ``Completely Unavailable`` hospitals never appear in ``alternative_compatible_hospitals``.
- Alternative hospitals are strictly review-only (``can_auto_assign=False``).
- Preserves strict separation of ``UNAVAILABLE`` (capacity=0), ``EXHAUSTED``
  (capacity>0, remaining=0), and ``UNKNOWN`` (missing/incomplete data).
- Never treats forecasted occupancy as confirmed available capacity.
- Critical unassigned emergencies always receive ``P1_IMMEDIATE`` priority.
- All automatic dispatch and reservation flags remain ``False``;
  ``requires_human_approval=True``.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Dict, FrozenSet, List, Literal, Optional, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .conflict_handler import ResourceConflictReport, ResourceState
from .resource_constraints import RESOURCE_NAMES, ResourceConstraintReport
from .schemas import (
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    SeverityLevel,
)

SCHEMA_VERSION = "1.0.0"

_UTIL_ATTR_MAP: Dict[str, str] = {
    "general_beds": "general_beds",
    "icu_beds": "icu_beds",
    "emergency_beds": "emergency_beds",
    "ventilators": "ventilators",
    "doctors": "doctors",
    "nurses": "nurses",
    "emergency_teams": "emergency_teams",
    "cardiologists_on_duty": "cardiologists",
    "neurologists_on_duty": "neurologists",
    "orthopaedic_specialists_on_duty": "orthopaedic_specialists",
    "trauma_specialists_on_duty": "trauma_specialists",
}

_DISALLOWED_EXACT_REVIEWER_IDS: FrozenSet[str] = frozenset({
    "llm", "ai", "agent", "bot", "chatbot", "model", "gpt", "chatgpt", "gemini",
    "claude", "auto", "automated", "system", "unknown", "none", "null", "n/a", "na",
    "copilot", "assistant", "orchestrator", "mediflow",
})

_DISALLOWED_REVIEWER_TOKENS: FrozenSet[str] = frozenset({
    "llm", "ai", "agent", "bot", "chatbot", "gpt", "chatgpt", "gemini", "claude",
    "copilot", "auto", "automated", "autonomous", "model",
})


class EscalationError(ValueError):
    """Base exception for escalation validation and transition errors."""


class InvalidEscalationTransitionError(EscalationError):
    """Raised when attempting an illegal escalation status transition."""


class UnauthorizedReviewerError(EscalationError):
    """Raised when a non-human, AI/LLM, or invalid reviewer attempts a transition."""


class EscalationPriority(str, Enum):
    """Deterministic escalation priority tiers mapped from clinician-confirmed severity."""

    P1_IMMEDIATE = "P1_IMMEDIATE"
    P2_URGENT = "P2_URGENT"
    P3_SUPERVISOR_REVIEW = "P3_SUPERVISOR_REVIEW"
    P4_QUEUE_REASSESS = "P4_QUEUE_REASSESS"


_SEVERITY_TO_PRIORITY: Dict[SeverityLevel, EscalationPriority] = {
    SeverityLevel.CRITICAL: EscalationPriority.P1_IMMEDIATE,
    SeverityLevel.HIGH: EscalationPriority.P2_URGENT,
    SeverityLevel.MODERATE: EscalationPriority.P3_SUPERVISOR_REVIEW,
    SeverityLevel.LOW: EscalationPriority.P4_QUEUE_REASSESS,
}

_PRIORITY_RANK: Dict[EscalationPriority, int] = {
    EscalationPriority.P1_IMMEDIATE: 0,
    EscalationPriority.P2_URGENT: 1,
    EscalationPriority.P3_SUPERVISOR_REVIEW: 2,
    EscalationPriority.P4_QUEUE_REASSESS: 3,
}


class EscalationStatus(str, Enum):
    """Lifecycle states for an unassigned emergency escalation."""

    PENDING_HUMAN_REVIEW = "PENDING_HUMAN_REVIEW"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    ESCALATED_EXTERNAL = "ESCALATED_EXTERNAL"
    RESOLVED_MANUALLY = "RESOLVED_MANUALLY"
    DISMISSED_WITH_REASON = "DISMISSED_WITH_REASON"


ALLOWED_ESCALATION_TRANSITIONS: Dict[EscalationStatus, FrozenSet[EscalationStatus]] = {
    EscalationStatus.PENDING_HUMAN_REVIEW: frozenset({
        EscalationStatus.ACKNOWLEDGED,
        EscalationStatus.ESCALATED_EXTERNAL,
        EscalationStatus.RESOLVED_MANUALLY,
        EscalationStatus.DISMISSED_WITH_REASON,
    }),
    EscalationStatus.ACKNOWLEDGED: frozenset({
        EscalationStatus.ESCALATED_EXTERNAL,
        EscalationStatus.RESOLVED_MANUALLY,
        EscalationStatus.DISMISSED_WITH_REASON,
    }),
    EscalationStatus.ESCALATED_EXTERNAL: frozenset({
        EscalationStatus.RESOLVED_MANUALLY,
        EscalationStatus.DISMISSED_WITH_REASON,
    }),
    EscalationStatus.RESOLVED_MANUALLY: frozenset(),
    EscalationStatus.DISMISSED_WITH_REASON: frozenset(),
}


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(
            f"{field_name} must be a timezone-aware UTC datetime (e.g., '2025-06-29T20:00:00Z')."
        )
    return value.astimezone(timezone.utc)


def _validate_human_reviewer_id(reviewer_id: str) -> str:
    if not isinstance(reviewer_id, str):
        raise UnauthorizedReviewerError("reviewer_id must be a non-empty string.")
    cleaned = reviewer_id.strip()
    if not cleaned:
        raise UnauthorizedReviewerError("reviewer_id must be non-empty.")
    lowered = cleaned.lower()
    if lowered in _DISALLOWED_EXACT_REVIEWER_IDS:
        raise UnauthorizedReviewerError(
            f"Reviewer '{cleaned}' is disallowed: AI, LLM, and automated actors cannot change escalation status."
        )
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", lowered) if tok}
    blocked = tokens & _DISALLOWED_REVIEWER_TOKENS
    if blocked:
        raise UnauthorizedReviewerError(
            f"Reviewer '{cleaned}' rejected due to automated/AI token(s) {sorted(blocked)}. "
            "Only genuine human reviewers may update escalation status."
        )
    return cleaned


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ResourceShortfall(_StrictModel):
    """Observed shortfall details for a single resource at an alternative hospital."""

    resource_name: str
    required_quantity: int = Field(ge=1)
    observed_capacity: Optional[int] = Field(default=None, ge=0)
    observed_remaining: Optional[int] = Field(default=None, ge=0)
    shortfall_quantity: Optional[int] = Field(default=None, ge=0)
    resource_state: ResourceState


class AlternativeHospitalOption(_StrictModel):
    """Review-only compatible alternative hospital (NEVER auto-assigned)."""

    hospital_id: str
    operating_status: Literal["Operational", "Temporarily Limited"]
    is_restricted: bool
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    distance_km: Optional[float] = Field(default=None, ge=0.0)
    travel_cost: Optional[float] = Field(default=None, ge=0.0)
    is_straight_line_distance: bool = True
    shortfalls: List[ResourceShortfall] = Field(default_factory=list)
    can_auto_assign: Literal[False] = False
    review_status: Literal["NOT_CURRENTLY_AVAILABLE_HUMAN_REVIEW_ONLY"] = (
        "NOT_CURRENTLY_AVAILABLE_HUMAN_REVIEW_ONLY"
    )
    notes: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _enforce_restricted_cap(self) -> "AlternativeHospitalOption":
        if self.operating_status == "Temporarily Limited" and self.dispatch_capacity_factor > 0.50:
            raise ValueError(
                f"Temporarily Limited alternative hospital {self.hospital_id} cannot exceed 0.50 capacity factor."
            )
        return self


class EscalationAuditEvent(_StrictModel):
    """Immutable append-only lifecycle audit entry for one escalation record."""

    event_type: Literal["ESCALATION_CREATED", "HUMAN_STATUS_TRANSITION"]
    previous_status: Optional[EscalationStatus] = None
    new_status: EscalationStatus
    actor_id: str = Field(min_length=1, max_length=128)
    actor_type: Literal["SYSTEM_AUDIT_INIT", "HUMAN_REVIEWER"]
    note: str = Field(min_length=1, max_length=1000)
    timestamp_utc: datetime

    @field_validator("timestamp_utc")
    @classmethod
    def _tz_aware(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "timestamp_utc")

    @model_validator(mode="after")
    def _validate_actor(self) -> "EscalationAuditEvent":
        if self.event_type == "HUMAN_STATUS_TRANSITION":
            if self.actor_type != "HUMAN_REVIEWER":
                raise ValueError("HUMAN_STATUS_TRANSITION must have actor_type='HUMAN_REVIEWER'.")
            _validate_human_reviewer_id(self.actor_id)
        return self


class UnassignedEscalationRecord(_StrictModel):
    """Per-emergency escalation record preserving rejection reasons and audit trail."""

    escalation_id: str
    emergency_id: str
    patient_id: str
    clinician_confirmed_severity: SeverityLevel
    priority: EscalationPriority
    escalation_status: EscalationStatus
    attribution_status: Literal["ATTRIBUTED", "UNKNOWN"]
    attribution_basis: str
    optimization_status: OptimizationStatus
    hospital_rejection_reasons: Dict[str, List[str]] = Field(default_factory=dict)
    alternative_compatible_hospitals: List[AlternativeHospitalOption] = Field(default_factory=list)
    recommended_actions: List[str] = Field(min_length=1)
    audit_history: List[EscalationAuditEvent] = Field(min_length=1)
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: bool = True

    @model_validator(mode="after")
    def _enforce_priority_and_history(self) -> "UnassignedEscalationRecord":
        expected_prio = _SEVERITY_TO_PRIORITY[self.clinician_confirmed_severity]
        if self.priority != expected_prio:
            raise ValueError(
                f"Severity '{self.clinician_confirmed_severity.value}' must map to priority "
                f"'{expected_prio.value}', got '{self.priority.value}'."
            )
        if self.audit_history[-1].new_status != self.escalation_status:
            raise ValueError(
                "Latest audit_history event status must match current escalation_status."
            )
        for alt in self.alternative_compatible_hospitals:
            if alt.operating_status == "Completely Unavailable":  # type: ignore[comparison-overlap]
                raise ValueError(
                    f"Completely Unavailable hospital {alt.hospital_id} cannot appear in alternatives."
                )
        return self


class EscalationReport(_StrictModel):
    """Structured escalation queue report for human EMS supervisors."""

    schema_version: str = SCHEMA_VERSION
    optimization_id: str
    optimization_status: OptimizationStatus
    generated_at_utc: datetime
    escalation_required: bool
    total_unassigned: int = Field(ge=0)
    priority_counts: Dict[str, int]
    escalation_records: List[UnassignedEscalationRecord] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: bool = True

    @field_validator("generated_at_utc")
    @classmethod
    def _tz_aware(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "generated_at_utc")

    @model_validator(mode="after")
    def _validate_counts(self) -> "EscalationReport":
        if self.total_unassigned != len(self.escalation_records):
            raise ValueError(
                f"total_unassigned ({self.total_unassigned}) != len(escalation_records) ({len(self.escalation_records)})."
            )
        return self


def _classify_state(capacity: int, remaining: int) -> ResourceState:
    if capacity == 0:
        return "UNAVAILABLE"
    if remaining == 0:
        return "EXHAUSTED"
    return "AVAILABLE"


def _tailored_actions(
    severity: SeverityLevel,
    opt_status: OptimizationStatus,
    attr_status: Literal["ATTRIBUTED", "UNKNOWN"],
    has_alternatives: bool,
) -> List[str]:
    actions: List[str] = []
    if opt_status == OptimizationStatus.STALE_DATA_REJECTED:
        actions.append("DATA_REFRESH_REQUIRED: Refresh stale or future-dated hospital resource feeds and re-run optimization.")
    elif opt_status == OptimizationStatus.INVALID_REQUEST:
        actions.append("REQUEST_CORRECTION_REQUIRED: Resolve invalid inputs or missing travel costs before re-running optimization.")
    elif opt_status == OptimizationStatus.SOLVER_TIMEOUT:
        actions.append("MANUAL_SOLVER_TIMEOUT_REVIEW: Review compatible hospitals manually or re-run with a larger solve time limit.")
    elif opt_status == OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS:
        actions.append("NO_COMPATIBLE_FACILITY: Expand catchment area or activate inter-facility stabilization / mutual-aid protocols.")

    if attr_status == "UNKNOWN":
        actions.append("VERIFY_INCOMPLETE_DATA: Exact bottleneck attribution is UNKNOWN; confirm live hospital resource counts manually.")

    if severity == SeverityLevel.CRITICAL:
        actions.append("P1_IMMEDIATE_MEDICAL_CONTROL: Notify medical control immediately for critical unassigned emergency.")
        actions.append("MUTUAL_AID_ACTIVATION: Consider regional mutual-aid, diversion overrides, or stabilization protocols (human approval required).")
    elif severity == SeverityLevel.HIGH:
        actions.append("P2_URGENT_SUPERVISOR_ACTION: Escalate urgently to EMS supervisor to inspect alternative facilities or upcoming discharges.")
    elif severity == SeverityLevel.MODERATE:
        actions.append("P3_SUPERVISOR_REVIEW: Monitor resource release and review candidate alternatives manually.")
    else:
        actions.append("P4_QUEUE_REASSESSMENT: Retain in queue and re-evaluate on next resource update cycle.")

    if has_alternatives:
        actions.append(
            "MANUAL_ALTERNATIVE_CHECK: Review alternative_compatible_hospitals (NOT currently available; never auto-assigned)."
        )
    return list(dict.fromkeys(actions))


def build_escalation_report(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
    result: OptimizationResult,
    conflict_report: ResourceConflictReport,
    generated_at_utc: Optional[datetime] = None,
) -> EscalationReport:
    """Build a priority-sorted per-emergency escalation report from existing Phase 5 outputs."""
    if not isinstance(request, OptimizationRequest):
        raise TypeError(f"Expected OptimizationRequest, got {type(request).__name__}.")
    if not isinstance(constraint_report, ResourceConstraintReport):
        raise TypeError(f"Expected ResourceConstraintReport, got {type(constraint_report).__name__}.")
    if not isinstance(result, OptimizationResult):
        raise TypeError(f"Expected OptimizationResult, got {type(result).__name__}.")
    if not isinstance(conflict_report, ResourceConflictReport):
        raise TypeError(f"Expected ResourceConflictReport, got {type(conflict_report).__name__}.")

    gen_ts = (
        _ensure_utc(generated_at_utc, "generated_at_utc")
        if generated_at_utc is not None
        else datetime.now(timezone.utc)
    )

    warnings: List[str] = [
        "SYNTHETIC_DATA_ONLY: Escalation records reflect simulated scenario data, NOT live hospital availability.",
        "NO_FORECAST_USED_AS_CAPACITY: Forecasted occupancy was NOT interpreted as confirmed available capacity.",
        "HUMAN_APPROVAL_REQUIRED: Alternative hospitals are strictly review-only and can never be auto-assigned.",
    ]

    pat_map = {p.emergency_id: p for p in request.patients}
    h_const_map = {h.hospital_id: h for h in constraint_report.hospital_capacity_constraints}
    p_const_map = {p.emergency_id: p for p in constraint_report.patient_eligibility_constraints}
    util_map: Dict[str, HospitalResourceUtilization] = {
        u.hospital_id: u for u in result.hospital_resource_utilization
    }
    conflict_by_eid = {d.emergency_id: d for d in conflict_report.unassigned_conflict_details}

    # Index pre-solve rejection reasons by (emergency_id -> hospital_id -> [reasons]).
    presolve_rej: Dict[str, Dict[str, List[str]]] = {}
    for pair in constraint_report.rejected_patient_hospital_pairs:
        presolve_rej.setdefault(pair.emergency_id, {}).setdefault(pair.hospital_id, []).extend(pair.reasons)

    records: List[UnassignedEscalationRecord] = []
    prio_counts: Dict[str, int] = {p.value: 0 for p in EscalationPriority}

    for up in result.unassigned_patients:
        eid = up.emergency_id
        pat = pat_map.get(eid)
        p_c = p_const_map.get(eid)
        c_detail = conflict_by_eid.get(eid)
        priority = _SEVERITY_TO_PRIORITY[up.clinician_confirmed_severity]
        prio_counts[priority.value] += 1

        # 1. Unified per-hospital rejection reasons (pre-solve + post-solve bottlenecks).
        hosp_reasons: Dict[str, List[str]] = {}
        for hid, rlist in sorted(presolve_rej.get(eid, {}).items()):
            hosp_reasons[hid] = list(dict.fromkeys(rlist))
        if c_detail is not None:
            for b in c_detail.bottlenecks:
                existing = hosp_reasons.setdefault(b.hospital_id, [])
                if b.reason_code not in existing:
                    existing.append(b.reason_code)
        hosp_reasons = {hid: hosp_reasons[hid] for hid in sorted(hosp_reasons.keys())}

        # 2. Attribution status (never guess when UNKNOWN).
        if c_detail is not None:
            attr_status = c_detail.attribution_status
            attr_basis = c_detail.attribution_basis
        elif result.optimization_status in (
            OptimizationStatus.STALE_DATA_REJECTED,
            OptimizationStatus.INVALID_REQUEST,
            OptimizationStatus.SOLVER_TIMEOUT,
        ):
            attr_status = "UNKNOWN"
            attr_basis = f"NON_EXHAUSTION_STATUS:{result.optimization_status.value}"
        else:
            attr_status = "UNKNOWN"
            attr_basis = "UNKNOWN_MISSING_CONFLICT_DETAIL"

        # 3. Review-only alternative compatible hospitals (strictly excludes Completely Unavailable!).
        alternatives: List[AlternativeHospitalOption] = []
        if p_c is not None:
            tc_map = pat.travel_cost_map() if pat is not None else {}
            candidate_hids = sorted(set(p_c.declared_compatible_hospital_ids))
            for hid in candidate_hids:
                h_c = h_const_map.get(hid)
                if h_c is None:
                    continue
                if h_c.operating_status == "Completely Unavailable" or not h_c.accepts_assignments:
                    continue  # Strictly never surface Completely Unavailable hospitals!

                u = util_map.get(hid)
                shortfalls: List[ResourceShortfall] = []
                for res_name in RESOURCE_NAMES:
                    needed = int(p_c.resource_demands.get(res_name, 0))
                    if needed <= 0:
                        continue
                    if u is None:
                        shortfalls.append(
                            ResourceShortfall(
                                resource_name=res_name,
                                required_quantity=needed,
                                observed_capacity=None,
                                observed_remaining=None,
                                shortfall_quantity=None,
                                resource_state="UNKNOWN",
                            )
                        )
                    else:
                        ru = getattr(u, _UTIL_ATTR_MAP[res_name])
                        cap, rem = int(ru.available), int(ru.remaining)
                        if rem < needed:
                            shortfalls.append(
                                ResourceShortfall(
                                    resource_name=res_name,
                                    required_quantity=needed,
                                    observed_capacity=cap,
                                    observed_remaining=rem,
                                    shortfall_quantity=needed - rem,
                                    resource_state=_classify_state(cap, rem),
                                )
                            )

                tc_obj = tc_map.get(hid)
                notes: List[str] = ["HUMAN_REVIEW_ONLY_NOT_AUTO_ASSIGNED"]
                if h_c.operating_status == "Temporarily Limited":
                    notes.append(
                        f"TEMPORARILY_LIMITED_50_PERCENT_CAP:factor={h_c.dispatch_capacity_factor:.2f}"
                    )
                if tc_obj is not None and tc_obj.is_straight_line_distance:
                    notes.append("STRAIGHT_LINE_DISTANCE_NOT_ROAD_TRAVEL_TIME")

                alternatives.append(
                    AlternativeHospitalOption(
                        hospital_id=hid,
                        operating_status=h_c.operating_status,  # type: ignore[arg-type]
                        is_restricted=(h_c.operating_status == "Temporarily Limited"),
                        dispatch_capacity_factor=h_c.dispatch_capacity_factor,
                        distance_km=tc_obj.distance_km if tc_obj is not None else None,
                        travel_cost=tc_obj.travel_cost if tc_obj is not None else None,
                        is_straight_line_distance=(tc_obj.is_straight_line_distance if tc_obj is not None else True),
                        shortfalls=shortfalls,
                        notes=notes,
                    )
                )

            # Sort alternatives: unrestricted before restricted, fewest shortfalls, lowest travel_cost, hospital_id.
            alternatives.sort(
                key=lambda a: (
                    1 if a.is_restricted else 0,
                    len(a.shortfalls),
                    float("inf") if a.travel_cost is None else a.travel_cost,
                    a.hospital_id,
                )
            )

        actions = _tailored_actions(
            severity=up.clinician_confirmed_severity,
            opt_status=result.optimization_status,
            attr_status=attr_status,
            has_alternatives=bool(alternatives),
        )
        init_event = EscalationAuditEvent(
            event_type="ESCALATION_CREATED",
            previous_status=None,
            new_status=EscalationStatus.PENDING_HUMAN_REVIEW,
            actor_id="escalation_builder",
            actor_type="SYSTEM_AUDIT_INIT",
            note=(
                f"Escalation created for unassigned {up.clinician_confirmed_severity.value} emergency "
                f"{eid} (optimization_status={result.optimization_status.value}, attribution={attr_status})."
            ),
            timestamp_utc=gen_ts,
        )

        records.append(
            UnassignedEscalationRecord(
                escalation_id=f"ESC-{request.optimization_id}-{eid}",
                emergency_id=eid,
                patient_id=up.patient_id,
                clinician_confirmed_severity=up.clinician_confirmed_severity,
                priority=priority,
                escalation_status=EscalationStatus.PENDING_HUMAN_REVIEW,
                attribution_status=attr_status,
                attribution_basis=attr_basis,
                optimization_status=result.optimization_status,
                hospital_rejection_reasons=hosp_reasons,
                alternative_compatible_hospitals=alternatives,
                recommended_actions=actions,
                audit_history=[init_event],
                is_synthetic_data=constraint_report.is_synthetic_data,
            )
        )

    # Sort queue strictly P1 -> P4, then deterministic emergency_id ascending.
    records.sort(key=lambda r: (_PRIORITY_RANK[r.priority], r.emergency_id))

    if prio_counts[EscalationPriority.P1_IMMEDIATE.value] > 0:
        warnings.append(
            f"P1_CRITICAL_ESCALATION:{prio_counts[EscalationPriority.P1_IMMEDIATE.value]} critical unassigned emergency(ies)."
        )

    return EscalationReport(
        optimization_id=request.optimization_id,
        optimization_status=result.optimization_status,
        generated_at_utc=gen_ts,
        escalation_required=(len(records) > 0),
        total_unassigned=len(records),
        priority_counts=prio_counts,
        escalation_records=records,
        warnings=list(dict.fromkeys(warnings)),
        is_synthetic_data=constraint_report.is_synthetic_data,
    )


def record_human_escalation_action(
    record: UnassignedEscalationRecord,
    new_status: EscalationStatus,
    reviewer_id: str,
    reviewer_note: str,
    timestamp_utc: datetime,
) -> UnassignedEscalationRecord:
    """Apply a validated human-only escalation lifecycle transition with append-only audit."""
    if not isinstance(record, UnassignedEscalationRecord):
        raise TypeError(f"Expected UnassignedEscalationRecord, got {type(record).__name__}.")
    if not isinstance(new_status, EscalationStatus):
        raise InvalidEscalationTransitionError(
            f"new_status must be an EscalationStatus enum, got {new_status!r}."
        )

    clean_reviewer = _validate_human_reviewer_id(reviewer_id)
    if not isinstance(reviewer_note, str) or not reviewer_note.strip():
        raise EscalationError("reviewer_note must be a non-empty string documenting the decision.")
    ts_utc = _ensure_utc(timestamp_utc, "timestamp_utc")

    allowed_next = ALLOWED_ESCALATION_TRANSITIONS.get(record.escalation_status, frozenset())
    if new_status not in allowed_next:
        raise InvalidEscalationTransitionError(
            f"Illegal escalation transition: {record.escalation_status.value} -> {new_status.value}. "
            f"Allowed: {sorted(s.value for s in allowed_next)}"
        )

    last_ts = record.audit_history[-1].timestamp_utc
    if ts_utc < last_ts:
        raise EscalationError(
            f"Audit timestamp ({ts_utc.isoformat()}) cannot precede previous event ({last_ts.isoformat()})."
        )

    event = EscalationAuditEvent(
        event_type="HUMAN_STATUS_TRANSITION",
        previous_status=record.escalation_status,
        new_status=new_status,
        actor_id=clean_reviewer,
        actor_type="HUMAN_REVIEWER",
        note=reviewer_note.strip(),
        timestamp_utc=ts_utc,
    )
    return record.model_copy(
        update={
            "escalation_status": new_status,
            "audit_history": [*record.audit_history, event],
        }
    )


def save_escalation_report(report: EscalationReport, output_path: Path) -> Path:
    """Persist a Pydantic-validated ``EscalationReport`` to JSON (never touches ``mediflow_output/``)."""
    if not isinstance(report, EscalationReport):
        raise TypeError(f"Expected EscalationReport, got {type(report).__name__}.")
    validated = EscalationReport.model_validate(report.model_dump(mode="python"))
    target = Path(output_path).resolve()
    if "mediflow_output" in {part.lower() for part in target.parts}:
        raise ValueError(
            f"Refusing to write escalation report inside read-only mediflow_output directory: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(validated.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    return target


def load_escalation_report(input_path: Path) -> EscalationReport:
    """Load and strictly validate an ``EscalationReport`` from a JSON file."""
    source = Path(input_path)
    if not source.is_file():
        raise FileNotFoundError(f"Escalation report file not found: {source}")
    return EscalationReport.model_validate_json(source.read_text(encoding="utf-8"))
