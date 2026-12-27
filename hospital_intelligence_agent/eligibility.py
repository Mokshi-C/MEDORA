"""Hard-constraint eligibility, operating-status restrictions, and resource checks."""
from __future__ import annotations

import math
from typing import Dict, List, Tuple

import pandas as pd

from .config import (
    ALLOCATABLE_RESOURCE_COLUMNS,
    LIMITED_DISPATCH_FACTOR,
    SPECIALTY_CAPABILITY_COLUMN,
    SPECIALTY_STAFF_REQUIREMENTS,
)
from .schemas import (
    DispatchAssessment,
    DispatchRequestConstraints,
    DispatchStatus,
    ObservedDispatchableResources,
    SpecialtyCheckResult,
    SpecialtyName,
)


def _limited_staff_ceilings(master_row: pd.Series) -> Dict[str, int]:
    """Compute Phase 2-consistent 50%-restricted upper bounds for staffing counts."""
    icu_cap = int(master_row["icu_bed_capacity"])
    ed_cap = int(master_row["emergency_bed_capacity"])
    total_cap = int(master_row["total_bed_capacity"])
    max_counts = {
        "cardiologists_on_duty": max(1, math.ceil(icu_cap / 18)),
        "neurologists_on_duty": max(1, math.ceil(icu_cap / 24)),
        "orthopaedic_specialists_on_duty": max(1, math.ceil(ed_cap / 9)),
        "trauma_specialists_on_duty": max(1, math.ceil(ed_cap / 11)),
        "emergency_doctors_on_duty": max(2, math.ceil(ed_cap / 3)),
        "nurses_on_duty": max(5, math.ceil(total_cap * 0.055)),
        "emergency_teams_available": max(1, math.ceil(ed_cap / 5)),
    }
    return {col: math.floor(val * LIMITED_DISPATCH_FACTOR) for col, val in max_counts.items()}


def apply_operating_status_restrictions(
    master_row: pd.Series,
    bed_row: pd.Series,
    res_row: pd.Series,
) -> Tuple[ObservedDispatchableResources, float, List[str], List[str]]:
    """Build ``ObservedDispatchableResources`` enforcing operating-status caps.

    Returns ``(resources, cap_factor, active_restrictions, warnings)``.
    """
    operating_status = str(master_row["operating_status"])
    raw_alloc: Dict[str, int] = {col: int(res_row[col]) for col in ALLOCATABLE_RESOURCE_COLUMNS}
    effective: Dict[str, int] = dict(raw_alloc)
    active_restrictions: List[str] = []
    warnings: List[str] = []
    cap_enforced = False

    occ_avail_gen = int(bed_row["available_general_beds"])
    occ_avail_icu = int(bed_row["available_icu_beds"])
    total_vents = int(res_row["total_ventilators"])

    if operating_status == "Completely Unavailable":
        cap_factor = 0.0
        active_restrictions.append("COMPLETELY_UNAVAILABLE_ZERO_DISPATCH_ALLOCATION")
        for col in ALLOCATABLE_RESOURCE_COLUMNS:
            if raw_alloc[col] != 0:
                cap_enforced = True
            effective[col] = 0
        if cap_enforced:
            warnings.append("NONZERO_RAW_RESOURCE_CLAMPED_FOR_UNAVAILABLE_HOSPITAL")

    elif operating_status == "Temporarily Limited":
        cap_factor = LIMITED_DISPATCH_FACTOR
        active_restrictions.append("TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP")

        ceilings: Dict[str, int] = {
            "available_general_beds": math.floor(
                min(occ_avail_gen, int(master_row["general_bed_capacity"])) * LIMITED_DISPATCH_FACTOR
            ),
            "available_icu_beds": math.floor(
                min(occ_avail_icu, int(master_row["icu_bed_capacity"])) * LIMITED_DISPATCH_FACTOR
            ),
            "available_emergency_beds": math.floor(
                int(master_row["emergency_bed_capacity"]) * LIMITED_DISPATCH_FACTOR
            ),
            "available_ventilators": (
                math.floor(total_vents * LIMITED_DISPATCH_FACTOR)
                if bool(master_row["offers_critical_care"])
                else 0
            ),
        }
        ceilings.update(_limited_staff_ceilings(master_row))

        for col, ceiling in ceilings.items():
            capped = min(raw_alloc[col], ceiling)
            if capped < raw_alloc[col]:
                cap_enforced = True
                warnings.append(f"DISPATCH_CAP_CLAMPED:{col}:{raw_alloc[col]}->{capped}")
            effective[col] = max(0, capped)

        # Teams cannot exceed floor(emergency_doctors_on_duty / 2).
        max_teams_by_docs = effective["emergency_doctors_on_duty"] // 2
        if effective["emergency_teams_available"] > max_teams_by_docs:
            cap_enforced = True
            warnings.append(
                f"DISPATCH_CAP_CLAMPED:emergency_teams_available:"
                f"{effective['emergency_teams_available']}->{max_teams_by_docs}"
            )
            effective["emergency_teams_available"] = max_teams_by_docs

    else:
        cap_factor = 1.0
        # Enforce specialty zeroing as a defensive guardrail even for Operational hospitals.
        if not bool(master_row["offers_critical_care"]) and effective["available_ventilators"] > 0:
            cap_enforced = True
            warnings.append("VENTILATORS_CLAMPED_NO_CRITICAL_CARE")
            effective["available_ventilators"] = 0

    # Common operational resource bottleneck warnings (informational, not auto-exclusions
    # unless a caller constraint requires them).
    if operating_status != "Completely Unavailable":
        if effective["available_general_beds"] == 0:
            warnings.append("ZERO_AVAILABLE_GENERAL_BEDS")
        if effective["available_icu_beds"] == 0:
            warnings.append("ZERO_AVAILABLE_ICU_BEDS")
        if effective["available_emergency_beds"] == 0:
            warnings.append("ZERO_AVAILABLE_EMERGENCY_BEDS")
        if effective["available_ventilators"] == 0:
            warnings.append("ZERO_AVAILABLE_VENTILATORS")
        if effective["emergency_doctors_on_duty"] == 0:
            warnings.append("ZERO_EMERGENCY_DOCTORS_ON_DUTY")
        if effective["emergency_teams_available"] == 0:
            warnings.append("ZERO_EMERGENCY_TEAMS_AVAILABLE")

    observed = ObservedDispatchableResources(
        data_source=str(res_row["data_source"]),
        resource_timestamp_utc=pd.Timestamp(res_row["timestamp"]).to_pydatetime(),
        resource_age_minutes=float(res_row["resource_age_minutes"]),
        resource_status="Unavailable" if operating_status == "Completely Unavailable" else str(res_row["resource_status"]),
        dispatch_cap_factor_applied=cap_factor,
        cap_enforced_against_raw_feed=cap_enforced,
        available_general_beds=effective["available_general_beds"],
        available_icu_beds=effective["available_icu_beds"],
        available_emergency_beds=effective["available_emergency_beds"],
        available_ventilators=effective["available_ventilators"],
        total_ventilators=total_vents,
        cardiologists_on_duty=effective["cardiologists_on_duty"],
        neurologists_on_duty=effective["neurologists_on_duty"],
        orthopaedic_specialists_on_duty=effective["orthopaedic_specialists_on_duty"],
        trauma_specialists_on_duty=effective["trauma_specialists_on_duty"],
        emergency_doctors_on_duty=effective["emergency_doctors_on_duty"],
        nurses_on_duty=effective["nurses_on_duty"],
        emergency_teams_available=effective["emergency_teams_available"],
        current_occupied_general_beds=int(bed_row["occupied_general_beds"]),
        current_occupied_icu_beds=int(bed_row["occupied_icu_beds"]),
        current_emergency_ward_occupancy=int(bed_row["emergency_ward_occupancy"]),
        pre_restriction_occupancy_available_general_beds=occ_avail_gen,
        pre_restriction_occupancy_available_icu_beds=occ_avail_icu,
    )
    return observed, cap_factor, active_restrictions, warnings


def evaluate_hospital_eligibility(
    master_row: pd.Series,
    observed: ObservedDispatchableResources,
    cap_factor: float,
    active_restrictions: List[str],
    warnings: List[str],
    constraints: DispatchRequestConstraints | None = None,
) -> DispatchAssessment:
    """Evaluate hard operating-status, medical-specialty, and resource constraints.

    Forecasts are intentionally NOT an input to this function so predicted occupancy
    can never override current dispatchable resources or hard compatibility rules.
    """
    operating_status = str(master_row["operating_status"])
    req = constraints or DispatchRequestConstraints()

    missing_specialties: List[SpecialtyName] = []
    unavailable_spec_resources: List[str] = []
    medical_exclusions: List[str] = []
    resource_exclusions: List[str] = []

    # 1. Hard specialty capability & specialty-staff checks.
    for spec in req.required_specialties:
        cap_col = SPECIALTY_CAPABILITY_COLUMN[spec]
        if not bool(master_row[cap_col]):
            missing_specialties.append(spec)
            medical_exclusions.append(f"MISSING_REQUIRED_SPECIALTY:{spec}")
        elif req.require_staff_on_duty_for_specialties:
            for res_col in SPECIALTY_STAFF_REQUIREMENTS[spec]:
                if getattr(observed, res_col) <= 0:
                    unavailable_spec_resources.append(res_col)
                    resource_exclusions.append(f"NO_REQUIRED_SPECIALTY_RESOURCE:{spec}:{res_col}")

    # 2. Hard resource compatibility & minimum-count checks.
    if req.requires_ventilator and not bool(master_row["offers_critical_care"]):
        if "critical_care" not in missing_specialties:
            missing_specialties.append("critical_care")
        medical_exclusions.append("MISSING_REQUIRED_SPECIALTY:critical_care_for_ventilator")

    min_checks = [
        ("available_general_beds", req.min_available_general_beds),
        ("available_icu_beds", max(req.min_available_icu_beds, 1 if req.requires_icu else 0)),
        ("available_emergency_beds", req.min_available_emergency_beds),
        ("available_ventilators", max(req.min_available_ventilators, 1 if req.requires_ventilator else 0)),
        ("emergency_doctors_on_duty", req.min_emergency_doctors),
        ("nurses_on_duty", req.min_nurses),
        ("emergency_teams_available", max(req.min_emergency_teams, 1 if req.requires_emergency_team else 0)),
    ]
    for field_name, required_min in min_checks:
        if required_min > 0 and getattr(observed, field_name) < required_min:
            resource_exclusions.append(
                f"INSUFFICIENT_RESOURCE:{field_name}:{getattr(observed, field_name)}<{required_min}"
            )

    specialty_check = SpecialtyCheckResult(
        required_specialties=list(req.required_specialties),
        all_required_offered=(len(missing_specialties) == 0),
        all_required_staff_available=(len(unavailable_spec_resources) == 0),
        missing_specialties=missing_specialties,
        unavailable_specialty_resources=list(dict.fromkeys(unavailable_spec_resources)),
    )

    # 3. Combine exclusions with strict precedence.
    exclusion_reasons: List[str] = []
    if operating_status == "Completely Unavailable":
        exclusion_reasons.append("OPERATING_STATUS_COMPLETELY_UNAVAILABLE")
    exclusion_reasons.extend(medical_exclusions)
    exclusion_reasons.extend(resource_exclusions)

    if operating_status == "Completely Unavailable":
        dispatch_eligible = False
        dispatch_status: DispatchStatus = "EXCLUDED_UNAVAILABLE"
    elif medical_exclusions:
        dispatch_eligible = False
        dispatch_status = "EXCLUDED_MEDICAL_INCOMPATIBILITY"
    elif resource_exclusions:
        dispatch_eligible = False
        dispatch_status = "EXCLUDED_INSUFFICIENT_RESOURCES"
    elif operating_status == "Temporarily Limited":
        dispatch_eligible = True
        dispatch_status = "ELIGIBLE_RESTRICTED"
    else:
        dispatch_eligible = True
        dispatch_status = "ELIGIBLE"

    return DispatchAssessment(
        dispatch_eligible=dispatch_eligible,
        dispatch_status=dispatch_status,
        operating_status=operating_status,  # type: ignore[arg-type]
        dispatch_capacity_factor=cap_factor,
        active_restrictions=active_restrictions,
        exclusion_reasons=exclusion_reasons,
        specialty_check=specialty_check,
        resource_warnings=warnings,
    )
