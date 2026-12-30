"""Phase 5 Step 5.5: Post-Solve Resource Conflict Analyzer & Escalation Helper.

Pure-Python audit module (no OR-Tools dependency) that analyzes the outcome of
``solve_optimization`` alongside the ``OptimizationRequest`` and
``ResourceConstraintReport`` to produce a deterministic, explainable conflict
report.

Safety & audit guarantees:
- NEVER invents resource availability or treats forecast capacity as observed.
- Strictly distinguishes **UNAVAILABLE** (``capacity == 0``) from **EXHAUSTED**
  (``capacity > 0`` and ``remaining == 0``); a zero-capacity resource is NEVER
  reported as exhausted.
- Clearly separates **observed facts** (capacity, allocated, remaining, assigned
  and displaced IDs) from **inferred bottleneck explanations**.
- If exact attribution cannot be established (e.g., missing/incomplete hospital
  utilization record or missing patient constraint), reports ``attribution_status="UNKNOWN"``
  rather than guessing.
- Purely deterministic output (no wall-clock fields).
- ``automatic_dispatch_performed=False``, ``requires_human_approval=True``,
  ``bed_reserved=False``, ``ambulance_dispatched=False``,
  ``forecast_used_as_capacity=False``.
"""
from __future__ import annotations

from typing import Dict, List, Literal, Optional, Set

from pydantic import BaseModel, ConfigDict, Field

from .resource_constraints import RESOURCE_NAMES, ResourceConstraintReport
from .schemas import (
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    SeverityLevel,
)

ResourceState = Literal["AVAILABLE", "EXHAUSTED", "UNAVAILABLE", "UNKNOWN"]
AttributionStatus = Literal["ATTRIBUTED", "UNKNOWN"]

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


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContestedResourceSummary(_StrictModel):
    """Observed conflict statistics for one ``(hospital_id, resource_name)`` pair."""

    hospital_id: str
    resource_name: str
    capacity: int = Field(ge=0)
    allocated: int = Field(ge=0)
    remaining: int = Field(ge=0)
    total_unconstrained_demand: int = Field(ge=0)
    resource_state: ResourceState
    is_exhausted: bool
    is_unavailable_zero_capacity: bool
    assigned_emergency_ids: List[str] = Field(default_factory=list)
    displaced_emergency_ids: List[str] = Field(default_factory=list)
    fact_basis: Literal["OBSERVED_POST_SOLVE_ACCOUNTING"] = "OBSERVED_POST_SOLVE_ACCOUNTING"


class ResourceBottleneck(_StrictModel):
    """Inferred binding constraint explaining why an unassigned emergency did not fit."""

    hospital_id: str
    resource_name: str
    required_quantity: int = Field(ge=1)
    observed_capacity: int = Field(ge=0)
    observed_remaining: int = Field(ge=0)
    resource_state: ResourceState
    explanation: str
    reason_code: str


class UnassignedConflictDetail(_StrictModel):
    """Conflict attribution for one unassigned emergency (uses UNKNOWN when unverifiable)."""

    emergency_id: str
    patient_id: str
    clinician_confirmed_severity: SeverityLevel
    declared_compatible_hospital_ids: List[str] = Field(default_factory=list)
    feasible_hospital_ids: List[str] = Field(default_factory=list)
    attribution_status: AttributionStatus
    attribution_basis: str
    bottlenecks: List[ResourceBottleneck] = Field(default_factory=list)
    summary_reason_codes: List[str] = Field(default_factory=list)


class RestrictedHospitalAssignmentSummary(_StrictModel):
    """Audit entry for an assignment routed to a ``Temporarily Limited`` hospital."""

    emergency_id: str
    patient_id: str
    hospital_id: str
    dispatch_capacity_factor: float = Field(ge=0.0, le=0.50)
    warning: str


class EscalationSummary(_StrictModel):
    """Human-in-the-loop escalation counts and recommended next actions."""

    escalation_required: bool
    unassigned_count: int = Field(ge=0)
    unassigned_critical_count: int = Field(ge=0)
    unassigned_high_count: int = Field(ge=0)
    unassigned_moderate_count: int = Field(ge=0)
    unassigned_low_count: int = Field(ge=0)
    recommended_actions: List[str] = Field(default_factory=list)


class ResourceConflictReport(_StrictModel):
    """Deterministic post-solve resource conflict report (no automatic dispatch)."""

    optimization_id: str
    contested_resources: List[ContestedResourceSummary] = Field(default_factory=list)
    exhausted_resources_by_hospital: Dict[str, List[str]] = Field(default_factory=dict)
    unavailable_resources_by_hospital: Dict[str, List[str]] = Field(default_factory=dict)
    unassigned_conflict_details: List[UnassignedConflictDetail] = Field(default_factory=list)
    restricted_hospital_assignments: List[RestrictedHospitalAssignmentSummary] = Field(
        default_factory=list
    )
    escalation_summary: EscalationSummary
    observed_facts_note: str = (
        "OBSERVED FACTS: capacity, allocated, remaining, assigned_emergency_ids, "
        "displaced_emergency_ids, and restricted_hospital_assignments are derived directly "
        "from validated inputs and solver output (synthetic scenario state, NOT live data)."
    )
    inferred_explanations_note: str = (
        "INFERRED EXPLANATIONS: unassigned_conflict_details.bottlenecks are inferred from "
        "post-solve remaining resource counts relative to each unassigned emergency's demand. "
        "When utilization or demand records are missing/incomplete, attribution_status is "
        "reported explicitly as UNKNOWN rather than guessed."
    )
    warnings: List[str] = Field(default_factory=list)
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: bool = True


def _classify_resource_state(capacity: int, remaining: int) -> ResourceState:
    if capacity == 0:
        return "UNAVAILABLE"
    if remaining == 0:
        return "EXHAUSTED"
    return "AVAILABLE"


def analyze_resource_conflicts(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
    result: OptimizationResult,
) -> ResourceConflictReport:
    """Analyze post-solve resource conflicts, saturation, and unassigned bottlenecks."""
    if not isinstance(request, OptimizationRequest):
        raise TypeError(f"Expected OptimizationRequest, got {type(request).__name__}.")
    if not isinstance(constraint_report, ResourceConstraintReport):
        raise TypeError(
            f"Expected ResourceConstraintReport, got {type(constraint_report).__name__}."
        )
    if not isinstance(result, OptimizationResult):
        raise TypeError(f"Expected OptimizationResult, got {type(result).__name__}.")

    warnings: List[str] = [
        "SYNTHETIC_DATA_ONLY: Conflict accounting reflects simulated scenario state, NOT live hospital availability.",
        "NO_FORECAST_USED_AS_CAPACITY: Forecasted occupancy was excluded from conflict and bottleneck analysis.",
        "HUMAN_APPROVAL_REQUIRED: Conflict report is decision-support audit output only; no beds reserved or ambulances dispatched.",
    ]

    if (
        constraint_report.optimization_id != request.optimization_id
        or result.optimization_id != request.optimization_id
    ):
        warnings.append(
            f"OPTIMIZATION_ID_MISMATCH:request={request.optimization_id},"
            f"constraints={constraint_report.optimization_id},result={result.optimization_id}"
        )

    h_const_map = {h.hospital_id: h for h in constraint_report.hospital_capacity_constraints}
    p_const_map = {p.emergency_id: p for p in constraint_report.patient_eligibility_constraints}
    util_map: Dict[str, HospitalResourceUtilization] = {
        u.hospital_id: u for u in result.hospital_resource_utilization
    }
    assigned_by_eid = {a.emergency_id: a.assigned_hospital_id for a in result.patient_assignments}
    assigned_eids_by_h: Dict[str, Set[str]] = {}
    for a in result.patient_assignments:
        assigned_eids_by_h.setdefault(a.assigned_hospital_id, set()).add(a.emergency_id)

    # 1. Exhausted (capacity > 0 and remaining == 0) vs. Unavailable (capacity == 0)
    exhausted_by_h: Dict[str, List[str]] = {}
    unavailable_by_h: Dict[str, List[str]] = {}
    for hid in sorted(h_const_map.keys()):
        u = util_map.get(hid)
        h_c = h_const_map[hid]
        exh: List[str] = []
        unavail: List[str] = []
        for res_name in RESOURCE_NAMES:
            if u is not None:
                ru = getattr(u, _UTIL_ATTR_MAP[res_name])
                cap, rem = int(ru.available), int(ru.remaining)
            else:
                cap = int(h_c.capacities.get(res_name, 0))
                rem = cap
            state = _classify_resource_state(cap, rem)
            if state == "UNAVAILABLE":
                unavail.append(res_name)
            elif state == "EXHAUSTED":
                exh.append(res_name)
        if exh:
            exhausted_by_h[hid] = exh
        if unavail:
            unavailable_by_h[hid] = unavail

    # 2. Contested resource summaries (observed facts)
    contested_summaries: List[ContestedResourceSummary] = []
    for sc in sorted(
        constraint_report.shared_resource_constraints,
        key=lambda item: (item.hospital_id, item.resource_name),
    ):
        hid = sc.hospital_id
        res_name = sc.resource_name
        u = util_map.get(hid)
        if u is not None:
            ru = getattr(u, _UTIL_ATTR_MAP[res_name])
            cap, alloc, rem = int(ru.available), int(ru.allocated), int(ru.remaining)
            state = _classify_resource_state(cap, rem)
        else:
            cap = int(sc.capacity)
            alloc = 0
            rem = cap
            state = "UNKNOWN"
            warnings.append(f"MISSING_UTILIZATION_RECORD:{hid}:{res_name}")

        if not sc.is_contended and state != "EXHAUSTED":
            continue

        competing_eids = sorted(sc.patient_demands.keys())
        assigned_here = sorted(
            eid for eid in competing_eids if assigned_by_eid.get(eid) == hid
        )
        # Displaced = competed for this hospital resource AND ended up unassigned globally
        # (patients assigned elsewhere are NOT counted as displaced!).
        unassigned_eid_set = {up.emergency_id for up in result.unassigned_patients}
        displaced = sorted(eid for eid in competing_eids if eid in unassigned_eid_set)

        contested_summaries.append(
            ContestedResourceSummary(
                hospital_id=hid,
                resource_name=res_name,
                capacity=cap,
                allocated=alloc,
                remaining=rem,
                total_unconstrained_demand=sc.total_unconstrained_demand,
                resource_state=state,
                is_exhausted=(state == "EXHAUSTED"),
                is_unavailable_zero_capacity=(state == "UNAVAILABLE"),
                assigned_emergency_ids=assigned_here,
                displaced_emergency_ids=displaced,
            )
        )

    # 3. Exact bottleneck attribution for unassigned emergencies (UNKNOWN when unverifiable)
    unassigned_details: List[UnassignedConflictDetail] = []
    sev_counts = {
        SeverityLevel.CRITICAL: 0,
        SeverityLevel.HIGH: 0,
        SeverityLevel.MODERATE: 0,
        SeverityLevel.LOW: 0,
    }
    for up in sorted(result.unassigned_patients, key=lambda item: item.emergency_id):
        sev_counts[up.clinician_confirmed_severity] += 1
        eid = up.emergency_id
        p_c = p_const_map.get(eid)
        if p_c is None:
            unassigned_details.append(
                UnassignedConflictDetail(
                    emergency_id=eid,
                    patient_id=up.patient_id,
                    clinician_confirmed_severity=up.clinician_confirmed_severity,
                    attribution_status="UNKNOWN",
                    attribution_basis="UNKNOWN_MISSING_PATIENT_CONSTRAINT_RECORD",
                    summary_reason_codes=["UNKNOWN"],
                )
            )
            warnings.append(f"BOTTLENECK_ATTRIBUTION_UNKNOWN:{eid}:missing_patient_constraint")
            continue

        bottlenecks: List[ResourceBottleneck] = []
        reason_codes: List[str] = []
        unknown_found = False

        # Candidate hospitals to inspect: feasible hospitals if any, else declared compatible.
        inspect_hids = (
            list(p_c.feasible_hospital_ids)
            if p_c.feasible_hospital_ids
            else list(p_c.declared_compatible_hospital_ids)
        )
        if not inspect_hids:
            reason_codes.append("NO_COMPATIBLE_HOSPITAL_DECLARED")
            unassigned_details.append(
                UnassignedConflictDetail(
                    emergency_id=eid,
                    patient_id=up.patient_id,
                    clinician_confirmed_severity=up.clinician_confirmed_severity,
                    declared_compatible_hospital_ids=[],
                    feasible_hospital_ids=[],
                    attribution_status="ATTRIBUTED",
                    attribution_basis="OBSERVED_NO_COMPATIBLE_HOSPITAL_DECLARED",
                    bottlenecks=[],
                    summary_reason_codes=reason_codes,
                )
            )
            continue

        for hid in sorted(inspect_hids):
            u = util_map.get(hid)
            h_c = h_const_map.get(hid)
            if u is None or h_c is None:
                unknown_found = True
                reason_codes.append(f"UNKNOWN:{hid}:missing_utilization_or_capacity")
                continue

            if h_c.operating_status == "Completely Unavailable" or not h_c.accepts_assignments:
                reason_codes.append(f"UNAVAILABLE_HOSPITAL:{hid}")
                continue

            for res_name in RESOURCE_NAMES:
                needed = int(p_c.resource_demands.get(res_name, 0))
                if needed <= 0:
                    continue
                ru = getattr(u, _UTIL_ATTR_MAP[res_name])
                cap, rem = int(ru.available), int(ru.remaining)
                if rem < needed:
                    state = _classify_resource_state(cap, rem)
                    if state == "UNAVAILABLE":
                        code = f"UNAVAILABLE_RESOURCE:{hid}:{res_name}:0<{needed}"
                        expl = (
                            f"{hid} has zero capacity (UNAVAILABLE, not exhausted) for "
                            f"{res_name}; requires {needed}."
                        )
                    else:
                        code = f"BOTTLENECK:{hid}:{res_name}:{rem}<{needed}"
                        expl = (
                            f"{hid} has {rem} remaining of {cap} {res_name} after higher-priority "
                            f"assignments (EXHAUSTED={state == 'EXHAUSTED'}); requires {needed}."
                        )
                    bottlenecks.append(
                        ResourceBottleneck(
                            hospital_id=hid,
                            resource_name=res_name,
                            required_quantity=needed,
                            observed_capacity=cap,
                            observed_remaining=rem,
                            resource_state=state,
                            explanation=expl,
                            reason_code=code,
                        )
                    )
                    reason_codes.append(code)

        if unknown_found and not bottlenecks:
            attr_status: AttributionStatus = "UNKNOWN"
            attr_basis = "UNKNOWN_INCOMPLETE_RESOURCE_UTILIZATION_DATA"
            if "UNKNOWN" not in reason_codes:
                reason_codes.append("UNKNOWN")
        elif bottlenecks:
            attr_status = "ATTRIBUTED"
            attr_basis = (
                "INFERRED_FROM_POST_SOLVE_REMAINING_CAPACITY"
                if not unknown_found
                else "PARTIAL_INFERENCE_WITH_UNKNOWN_HOSPITAL_DATA"
            )
        else:
            # Could not pinpoint a single remaining < needed bottleneck (e.g., solver timeout/infeasible).
            attr_status = "UNKNOWN"
            attr_basis = "UNKNOWN_NO_SINGLE_DEPLETED_RESOURCE_IDENTIFIED"
            reason_codes.append("UNKNOWN")

        unassigned_details.append(
            UnassignedConflictDetail(
                emergency_id=eid,
                patient_id=up.patient_id,
                clinician_confirmed_severity=up.clinician_confirmed_severity,
                declared_compatible_hospital_ids=list(p_c.declared_compatible_hospital_ids),
                feasible_hospital_ids=list(p_c.feasible_hospital_ids),
                attribution_status=attr_status,
                attribution_basis=attr_basis,
                bottlenecks=bottlenecks,
                summary_reason_codes=list(dict.fromkeys(reason_codes)),
            )
        )

    # 4. Restricted (Temporarily Limited) hospital assignments
    restricted_summaries: List[RestrictedHospitalAssignmentSummary] = []
    for a in sorted(result.patient_assignments, key=lambda item: item.emergency_id):
        if a.operating_status == "Temporarily Limited":
            h_c = h_const_map.get(a.assigned_hospital_id)
            factor = float(h_c.dispatch_capacity_factor) if h_c is not None else 0.50
            restricted_summaries.append(
                RestrictedHospitalAssignmentSummary(
                    emergency_id=a.emergency_id,
                    patient_id=a.patient_id,
                    hospital_id=a.assigned_hospital_id,
                    dispatch_capacity_factor=min(0.50, factor),
                    warning=(
                        f"TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP: {a.assigned_hospital_id} "
                        f"(factor={factor:.2f}) requires supervisor confirmation."
                    ),
                )
            )

    # 5. Escalation summary
    unassigned_total = len(result.unassigned_patients)
    crit_count = sev_counts[SeverityLevel.CRITICAL]
    high_count = sev_counts[SeverityLevel.HIGH]
    escalation_required = (unassigned_total > 0) or (len(restricted_summaries) > 0)
    actions: List[str] = []
    if crit_count > 0:
        actions.append(
            f"IMMEDIATE_ESCALATION: {crit_count} critical emergency(ies) unassigned — "
            "notify medical control and activate mutual-aid / expanded catchment protocols."
        )
    if high_count > 0:
        actions.append(
            f"URGENT_ESCALATION: {high_count} high-severity emergency(ies) unassigned — "
            "review regional hospital capacity and inter-facility stabilization options."
        )
    if unassigned_total > (crit_count + high_count):
        actions.append(
            f"SUPERVISOR_REVIEW: {unassigned_total - crit_count - high_count} moderate/low "
            "emergency(ies) unassigned — queue for reassessment upon resource release."
        )
    if restricted_summaries:
        actions.append(
            f"RESTRICTED_HOSPITAL_APPROVAL: {len(restricted_summaries)} assignment(s) involve "
            "Temporarily Limited hospitals — human supervisor sign-off required."
        )
    if not actions:
        actions.append(
            "STANDARD_HUMAN_APPROVAL: Review proposed assignments before confirming any transfer or bed reservation."
        )

    return ResourceConflictReport(
        optimization_id=request.optimization_id,
        contested_resources=contested_summaries,
        exhausted_resources_by_hospital=exhausted_by_h,
        unavailable_resources_by_hospital=unavailable_by_h,
        unassigned_conflict_details=unassigned_details,
        restricted_hospital_assignments=restricted_summaries,
        escalation_summary=EscalationSummary(
            escalation_required=escalation_required,
            unassigned_count=unassigned_total,
            unassigned_critical_count=crit_count,
            unassigned_high_count=high_count,
            unassigned_moderate_count=sev_counts[SeverityLevel.MODERATE],
            unassigned_low_count=sev_counts[SeverityLevel.LOW],
            recommended_actions=actions,
        ),
        warnings=list(dict.fromkeys(warnings)),
        is_synthetic_data=constraint_report.is_synthetic_data,
    )
