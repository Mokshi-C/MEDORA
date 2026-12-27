"""Phase 5 Step 5.4: Phase 3/4 -> Phase 5 Optimization Batch Builder.

Converts multiple clinician-confirmed ``PatientDispatchRequest`` objects and a
validated Phase 3 hospital snapshot into a single ``OptimizationRequest`` by
reusing Phase 4's ``evaluate_medical_compatibility`` and
``calculate_hospital_distances`` engines read-only.

Safety invariants:
- Medical compatibility remains a strict hard constraint (only compatible
  hospitals enter ``compatible_hospital_ids``).
- Capacities come exclusively from ``observed_dispatchable_resources``;
  ``forecast_t_plus_3h`` is NEVER used as confirmed capacity.
- Phase 3 operating-status restrictions (0% for ``Completely Unavailable``,
  <=50% cap for ``Temporarily Limited``) and synthetic provenance are preserved.
- Haversine straight-line km is explicitly marked ``is_straight_line_distance=True``
  and ``is_road_travel_time=False``.
- Does NOT run the solver or allocate/dispatch patients.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Union

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

from intelligent_dispatch_agent.compatibility import evaluate_medical_compatibility
from intelligent_dispatch_agent.distance import (
    DistanceCalculator,
    calculate_hospital_distances,
)
from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    Phase3HospitalSnapshot,
    ReportSource,
    consume_phase3_report,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

from .schemas import (
    HospitalTravelCost,
    OptimizationHospital,
    OptimizationObjective,
    OptimizationPatient,
    OptimizationRequest,
    SpecialistAvailability,
)


def _extract_hospital_report_source(
    snapshot_or_report: Union[Phase3HospitalSnapshot, ReportSource],
) -> ReportSource:
    """Recover a raw Phase 3 ``HospitalIntelligenceReport``-compatible source."""
    if not isinstance(snapshot_or_report, Phase3HospitalSnapshot):
        return snapshot_or_report

    # Reconstruct a validated HospitalIntelligenceReport view from the snapshot's
    # unmodified Phase 3 entries so each patient can be screened via Phase 4.
    all_entries = {
        e.hospital_id: e
        for e in (*snapshot_or_report.eligible_hospitals, *snapshot_or_report.excluded_hospitals)
    }
    hospitals_payload = [
        {
            "profile": entry.profile.model_dump(mode="python"),
            "dispatch_assessment": entry.dispatch_assessment.model_dump(mode="python"),
            "observed_dispatchable_resources": entry.observed_dispatchable_resources.model_dump(mode="python"),
            "forecast_t_plus_3h": entry.forecast_t_plus_3h.model_dump(mode="python"),
        }
        for _, entry in sorted(all_entries.items())
    ]
    unavail_ids = [
        hid for hid, e in sorted(all_entries.items()) if e.is_unavailable
    ]
    elig_ids = [
        hid for hid, e in sorted(all_entries.items()) if e.dispatch_assessment.dispatch_eligible
    ]
    restr_elig_ids = [
        hid
        for hid, e in sorted(all_entries.items())
        if e.dispatch_assessment.dispatch_eligible and e.is_restricted
    ]
    excl_ids = [
        hid for hid, e in sorted(all_entries.items()) if not e.dispatch_assessment.dispatch_eligible
    ]
    op_count = sum(1 for e in all_entries.values() if e.dispatch_assessment.operating_status == "Operational")
    lim_count = sum(1 for e in all_entries.values() if e.dispatch_assessment.operating_status == "Temporarily Limited")
    unavail_count = len(unavail_ids)

    from hospital_intelligence_agent.config import EXPECTED_FEATURES, SCHEMA_VERSION as P3_SCHEMA_VERSION

    report_dict = {
        "schema_version": P3_SCHEMA_VERSION,
        "generated_at_utc": snapshot_or_report.freshness.report_generated_at_utc,
        "as_of_timestamp_utc": snapshot_or_report.freshness.report_as_of_timestamp_utc,
        "forecast_horizon_hours": 3,
        "max_resource_staleness_minutes": snapshot_or_report.freshness.max_resource_staleness_minutes,
        "data_provenance": snapshot_or_report.provenance.model_dump(mode="python"),
        "request_constraints_applied": snapshot_or_report.constraints_passed.model_dump(mode="python"),
        "feature_columns_used": list(EXPECTED_FEATURES),
        "models_loaded": [],
        "model_caveats": list(snapshot_or_report.model_caveats),
        "safety_notices": list(snapshot_or_report.safety_notices),
        "summary": {
            "total_hospitals": len(all_entries),
            "operational_count": op_count,
            "temporarily_limited_count": lim_count,
            "completely_unavailable_count": unavail_count,
            "eligible_count": len(elig_ids),
            "eligible_restricted_count": len(restr_elig_ids),
            "excluded_count": len(excl_ids),
            "eligible_hospital_ids": elig_ids,
            "restricted_eligible_hospital_ids": restr_elig_ids,
            "excluded_hospital_ids": excl_ids,
            "unavailable_hospital_ids": unavail_ids,
        },
        "hospitals": hospitals_payload,
    }
    return HospitalIntelligenceReport.model_validate(report_dict)


def build_optimization_request_from_phase4(
    optimization_id: str,
    requests: Sequence[PatientDispatchRequest],
    hospital_snapshot_or_report: Union[Phase3HospitalSnapshot, ReportSource],
    request_timestamp_utc: Optional[datetime] = None,
    optimization_objective: OptimizationObjective = OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
    max_optimization_time_seconds: float = 10.0,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    distance_calculator: Optional[DistanceCalculator] = None,
) -> OptimizationRequest:
    """Build a validated ``OptimizationRequest`` from Phase 3 & Phase 4 outputs.

    Reuses Phase 4 ``consume_phase3_report``, ``evaluate_medical_compatibility``,
    and ``calculate_hospital_distances`` for every patient in ``requests``.
    """
    if not requests:
        raise ValueError("requests must contain at least one PatientDispatchRequest.")
    seen_eids = set()
    for req in requests:
        if not isinstance(req, PatientDispatchRequest):
            raise TypeError(
                f"Expected PatientDispatchRequest, got {type(req).__name__}."
            )
        if req.emergency_id in seen_eids:
            raise ValueError(f"Duplicate emergency_id in batch: '{req.emergency_id}'.")
        seen_eids.add(req.emergency_id)

    base_report_source = _extract_hospital_report_source(hospital_snapshot_or_report)

    opt_patients: List[OptimizationPatient] = []
    hospital_map: Dict[str, OptimizationHospital] = {}
    batch_ts: Optional[datetime] = (
        request_timestamp_utc.astimezone(timezone.utc)
        if request_timestamp_utc is not None
        else None
    )

    for pat_req in sorted(requests, key=lambda r: r.emergency_id):
        per_pat_snap = consume_phase3_report(
            report_source=base_report_source,
            request=pat_req,
            max_report_age_minutes=max_report_age_minutes,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
            require_constraints_match=False,
        )
        comp_report = evaluate_medical_compatibility(
            request=pat_req,
            snapshot=per_pat_snap,
            max_report_age_minutes=max_report_age_minutes,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
            evaluate_all_snapshot_hospitals=True,
        )
        dist_report = calculate_hospital_distances(
            request=pat_req,
            compatibility_report=comp_report,
            hospital_locations=per_pat_snap,
            calculator=distance_calculator,
        )

        # Build OptimizationHospital list once from observed_dispatchable_resources ONLY
        # (never reads forecast_t_plus_3h!).
        if not hospital_map:
            for entry in sorted(
                (*per_pat_snap.eligible_hospitals, *per_pat_snap.excluded_hospitals),
                key=lambda e: e.hospital_id,
            ):
                obs = entry.observed_dispatchable_resources
                op_status = entry.dispatch_assessment.operating_status
                is_unavail = op_status == "Completely Unavailable"
                hospital_map[entry.hospital_id] = OptimizationHospital(
                    hospital_id=entry.hospital_id,
                    operating_status=op_status,
                    available_general_beds=0 if is_unavail else obs.available_general_beds,
                    available_icu_beds=0 if is_unavail else obs.available_icu_beds,
                    available_emergency_beds=0 if is_unavail else obs.available_emergency_beds,
                    available_ventilators=0 if is_unavail else obs.available_ventilators,
                    available_doctors=0 if is_unavail else obs.emergency_doctors_on_duty,
                    available_nurses=0 if is_unavail else obs.nurses_on_duty,
                    available_emergency_teams=0 if is_unavail else obs.emergency_teams_available,
                    available_specialists=SpecialistAvailability(
                        cardiologists_on_duty=0 if is_unavail else obs.cardiologists_on_duty,
                        neurologists_on_duty=0 if is_unavail else obs.neurologists_on_duty,
                        orthopaedic_specialists_on_duty=0 if is_unavail else obs.orthopaedic_specialists_on_duty,
                        trauma_specialists_on_duty=0 if is_unavail else obs.trauma_specialists_on_duty,
                    ),
                    dispatch_capacity_factor=0.0 if is_unavail else entry.dispatch_assessment.dispatch_capacity_factor,
                    resource_timestamp_utc=obs.resource_timestamp_utc,
                    is_synthetic=obs.is_synthetic,
                    is_live_hospital_data=per_pat_snap.provenance.is_live_hospital_data,
                    is_confirmed_live_availability=obs.is_confirmed_live_availability,
                    data_source=obs.data_source,
                    forecast_used_as_capacity=False,
                )

        if batch_ts is None:
            batch_ts = pat_req.request_timestamp_utc.astimezone(timezone.utc)

        # Populate compatible hospitals and complete Haversine travel costs strictly
        # from Step 4.3 + Step 4.4 outputs.
        compat_ids = list(comp_report.compatible_hospital_ids)
        dist_by_id = {d.hospital_id: d for d in dist_report.results}
        travel_costs: List[HospitalTravelCost] = []
        for hid in compat_ids:
            d_res = dist_by_id[hid]
            if d_res.distance_km is None:
                raise ValueError(
                    f"Missing calculated distance for compatible hospital '{hid}' "
                    f"on emergency '{pat_req.emergency_id}'."
                )
            travel_costs.append(
                HospitalTravelCost(
                    hospital_id=hid,
                    distance_km=d_res.distance_km,
                    travel_time_minutes=None,
                    is_straight_line_distance=d_res.is_straight_line_distance,
                    is_road_travel_time=False,
                    travel_cost=d_res.distance_km,
                )
            )

        opt_patients.append(
            OptimizationPatient(
                patient_id=pat_req.patient_id,
                emergency_id=pat_req.emergency_id,
                clinician_confirmed_severity=pat_req.clinician_confirmed_severity,
                severity_source=pat_req.severity_source,
                confirmed_by_clinician_id=pat_req.confirmed_by_clinician_id,
                llm_determined_severity=False,
                llm_diagnosed=False,
                required_specialty=pat_req.required_specialty,
                additional_required_specialties=list(pat_req.additional_required_specialties),
                required_bed_type=pat_req.required_bed_type,
                requires_icu=pat_req.requires_icu,
                requires_ventilator=pat_req.requires_ventilator,
                additional_resource_requirements=pat_req.additional_resource_requirements,
                compatible_hospital_ids=compat_ids,
                hospital_travel_costs=travel_costs,
            )
        )

    assert batch_ts is not None
    return OptimizationRequest(
        optimization_id=optimization_id,
        patients=opt_patients,
        hospitals=[hospital_map[hid] for hid in sorted(hospital_map.keys())],
        optimization_objective=optimization_objective,
        request_timestamp_utc=batch_ts,
        max_optimization_time_seconds=max_optimization_time_seconds,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
        metadata={
            "built_from": "phase3_phase4_batch_builder",
            "is_straight_line_distance": True,
            "is_synthetic_data": True,
            "forecast_used_as_capacity": False,
        },
    )
