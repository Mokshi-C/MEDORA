"""Phase 7 Step 7.2: Deterministic Reassessment Engine.

Compares previous and updated hospital intelligence snapshots, previous
optimization results, current emergency requests, and updated resource
constraints to determine whether existing recommendations are invalidated and
whether CP-SAT reoptimization is required.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from resource_optimization_engine.conflict_handler import ResourceConflictReport
from resource_optimization_engine.schemas import OptimizationResult

from .change_detector import detect_changes
from .schemas import HospitalSnapshotDiff, ReassessmentReport, ReplanningEvent

_BED_ATTR = {
    "general": "available_general_beds",
    "icu": "available_icu_beds",
    "emergency": "available_emergency_beds",
}

_SPEC_ATTR = {
    "cardiology": "cardiologists_on_duty",
    "neurology": "neurologists_on_duty",
    "orthopaedics": "orthopaedic_specialists_on_duty",
    "trauma_care": "trauma_specialists_on_duty",
}


def assess_replanning_need(
    reassessment_id: str,
    previous_report: HospitalIntelligenceReport,
    updated_report: HospitalIntelligenceReport,
    previous_result: Optional[OptimizationResult],
    previous_emergency_ids: Sequence[str],
    current_requests: Sequence[PatientDispatchRequest],
    conflict_report: Optional[ResourceConflictReport] = None,
    reference_timestamp_utc=None,
    max_report_age_minutes: int = 0,
) -> tuple[ReassessmentReport, List[ReplanningEvent]]:
    """Evaluate all changes and flag invalidated previous assignments deterministically."""
    current_eids = [r.emergency_id for r in current_requests]
    events, diff = detect_changes(
        previous_report=previous_report,
        updated_report=updated_report,
        previous_emergency_ids=previous_emergency_ids,
        current_emergency_ids=current_eids,
        conflict_report=conflict_report,
        reference_timestamp_utc=reference_timestamp_utc,
        max_report_age_minutes=max_report_age_minutes,
    )

    upd_map = {h.profile.hospital_id: h for h in updated_report.hospitals}
    req_map = {r.emergency_id: r for r in current_requests}
    invalidated_eids: List[str] = []
    invalidation_reasons: Dict[str, List[str]] = {}
    warnings: List[str] = []

    if previous_result is not None:
        for asn in sorted(previous_result.patient_assignments, key=lambda a: a.emergency_id):
            reasons: List[str] = []
            u_rec = upd_map.get(asn.assigned_hospital_id)
            pat_req = req_map.get(asn.emergency_id)

            if u_rec is None:
                reasons.append(f"HOSPITAL_MISSING_FROM_UPDATED_SNAPSHOT:{asn.assigned_hospital_id}")
            else:
                if u_rec.dispatch_assessment.operating_status == "Completely Unavailable":
                    reasons.append(f"ASSIGNED_HOSPITAL_UNAVAILABLE:{asn.assigned_hospital_id}")
                elif not u_rec.dispatch_assessment.dispatch_eligible:
                    reasons.append(f"ASSIGNED_HOSPITAL_NO_LONGER_ELIGIBLE:{asn.assigned_hospital_id}")

                obs = u_rec.observed_dispatchable_resources
                bed_attr = _BED_ATTR.get(asn.required_bed_type)
                if bed_attr and int(getattr(obs, bed_attr, 0) or 0) < 1:
                    reasons.append(f"INSUFFICIENT_{asn.required_bed_type.upper()}_BEDS")
                if asn.uses_icu and int(obs.available_icu_beds or 0) < 1:
                    reasons.append("INSUFFICIENT_ICU_BEDS")
                if asn.uses_ventilator and int(obs.available_ventilators or 0) < 1:
                    reasons.append("INSUFFICIENT_VENTILATORS")
                if pat_req is not None:
                    spec_attr = _SPEC_ATTR.get(pat_req.required_specialty.value)
                    if (
                        spec_attr
                        and pat_req.additional_resource_requirements.require_staff_on_duty_for_specialties
                        and int(getattr(obs, spec_attr, 0) or 0) < 1
                    ):
                        reasons.append(f"SPECIALIST_UNAVAILABLE:{spec_attr}")

            if reasons:
                invalidated_eids.append(asn.emergency_id)
                invalidation_reasons[asn.emergency_id] = reasons

    reason_codes: List[str] = []
    if diff.stale_data_detected:
        reason_codes.append("STALE_HOSPITAL_DATA")
        warnings.append("STALE_HOSPITAL_DATA: Updated snapshot failed freshness check.")
    if invalidated_eids:
        reason_codes.append("PREVIOUS_RECOMMENDATIONS_INVALIDATED")
    if diff.newly_unavailable_hospitals:
        reason_codes.append("NEWLY_UNAVAILABLE_HOSPITALS")
    if diff.has_capacity_reduction:
        reason_codes.append("CAPACITY_REDUCED")
    if diff.has_capacity_increase:
        reason_codes.append("CAPACITY_INCREASED")
    if diff.newly_registered_emergency_ids:
        reason_codes.append("NEW_EMERGENCIES_REGISTERED")
    if diff.eligibility_changed_hospitals:
        reason_codes.append("HOSPITAL_ELIGIBILITY_CHANGED")
    if diff.resource_conflict_detected:
        reason_codes.append("ACTIVE_RESOURCE_CONFLICT")

    requires_reopt = (not diff.stale_data_detected) and bool(
        invalidated_eids
        or diff.newly_unavailable_hospitals
        or diff.newly_available_hospitals
        or diff.has_capacity_reduction
        or diff.has_capacity_increase
        or diff.newly_registered_emergency_ids
        or diff.eligibility_changed_hospitals
        or diff.status_changes
    )

    report = ReassessmentReport(
        reassessment_id=reassessment_id,
        requires_reoptimization=requires_reopt,
        reason_codes=reason_codes,
        invalidated_emergency_ids=sorted(set(invalidated_eids)),
        invalidation_reasons=invalidation_reasons,
        diff=diff,
        warnings=warnings,
    )
    return report, events
