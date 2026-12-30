"""Phase 5 Step 5.2: Deterministic Hospital Resource Constraint Builder.

Prepares validated linear resource-capacity, patient-eligibility, and
shared-resource inequality descriptors for downstream consumption by
Google OR-Tools CP-SAT (Step 5.3).

Safety & design guarantees:
- Purely deterministic: identical ``OptimizationRequest`` inputs always
  produce identical ``ResourceConstraintReport`` outputs (no wall-clock fields).
- Zero double-counting: overlapping requirements (e.g., ``required_bed_type='icu'``
  plus ``requires_icu=True``, or ``requires_ventilator=True`` plus
  ``min_available_ventilators=1``) combine via ``max(...)``, never ``+``.
- Hard constraints only:
    * Patients can only be assigned to compatible, open hospitals.
    * ``Completely Unavailable`` hospitals never accept assignments.
    * ``Temporarily Limited`` hospitals must satisfy ``dispatch_capacity_factor <= 0.50``.
    * Missing, null, boolean, non-integer, negative, or stale resources fail validation
      and are NEVER assumed available.
    * Predicted occupancy (forecast data) is NEVER used as confirmed capacity.
- NO CP-SAT solver logic and NO automatic allocation in Step 5.2.
"""
from __future__ import annotations

from datetime import timezone
from typing import Any, Dict, List, Literal, Tuple

from pydantic import BaseModel, ConfigDict, Field

from .schemas import (
    BedType,
    OptimizationHospital,
    OptimizationPatient,
    OptimizationRequest,
    SpecialtyName,
)

RESOURCE_NAMES: Tuple[str, ...] = (
    "general_beds",
    "icu_beds",
    "emergency_beds",
    "ventilators",
    "doctors",
    "nurses",
    "emergency_teams",
    "cardiologists_on_duty",
    "neurologists_on_duty",
    "orthopaedic_specialists_on_duty",
    "trauma_specialists_on_duty",
)

_SPECIALTY_TO_SPECIALIST_RESOURCE: Dict[SpecialtyName, str] = {
    SpecialtyName.CARDIOLOGY: "cardiologists_on_duty",
    SpecialtyName.NEUROLOGY: "neurologists_on_duty",
    SpecialtyName.ORTHOPAEDICS: "orthopaedic_specialists_on_duty",
    SpecialtyName.TRAUMA_CARE: "trauma_specialists_on_duty",
}

_HOSPITAL_RESOURCE_ATTRS: Tuple[Tuple[str, str, bool], ...] = (
    # (canonical_resource_name, attribute_path, is_specialist_sub_attr)
    ("general_beds", "available_general_beds", False),
    ("icu_beds", "available_icu_beds", False),
    ("emergency_beds", "available_emergency_beds", False),
    ("ventilators", "available_ventilators", False),
    ("doctors", "available_doctors", False),
    ("nurses", "available_nurses", False),
    ("emergency_teams", "available_emergency_teams", False),
    ("cardiologists_on_duty", "cardiologists_on_duty", True),
    ("neurologists_on_duty", "neurologists_on_duty", True),
    ("orthopaedic_specialists_on_duty", "orthopaedic_specialists_on_duty", True),
    ("trauma_specialists_on_duty", "trauma_specialists_on_duty", True),
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HospitalCapacityConstraint(_StrictModel):
    """Validated per-hospital resource capacities and operating-status bounds."""

    hospital_id: str
    operating_status: str
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    accepts_assignments: bool
    is_restricted: bool
    capacities: Dict[str, int]
    resource_age_minutes: float = Field(ge=0.0)
    is_synthetic: bool


class PatientEligibilityConstraint(_StrictModel):
    """Per-patient hard resource demands (no double-counting) and allowed hospitals."""

    patient_id: str
    emergency_id: str
    required_specialty: str
    all_required_specialties: List[str]
    required_bed_type: str
    requires_icu: bool
    requires_ventilator: bool
    resource_demands: Dict[str, int]
    declared_compatible_hospital_ids: List[str]
    feasible_hospital_ids: List[str]
    has_at_least_one_feasible_hospital: bool


class SharedResourceConstraint(_StrictModel):
    """Linear shared-resource inequality ready for CP-SAT: sum(coeff_i * x_{i,h}) <= capacity."""

    constraint_id: str
    hospital_id: str
    resource_name: str
    capacity: int = Field(ge=0)
    patient_demands: Dict[str, int]
    total_unconstrained_demand: int = Field(ge=0)
    is_contended: bool


class RejectedPatientHospitalPair(_StrictModel):
    """Audit record for a disallowed or infeasible (emergency_id, hospital_id) assignment pair."""

    emergency_id: str
    patient_id: str
    hospital_id: str
    reasons: List[str]


class ResourceConstraintReport(_StrictModel):
    """Deterministic constraint-preparation report for OR-Tools CP-SAT."""

    optimization_id: str
    hospital_capacity_constraints: List[HospitalCapacityConstraint]
    patient_eligibility_constraints: List[PatientEligibilityConstraint]
    shared_resource_constraints: List[SharedResourceConstraint]
    rejected_patient_hospital_pairs: List[RejectedPatientHospitalPair]
    validation_errors: List[str]
    warnings: List[str]
    is_feasible_input: bool
    forecast_used_as_capacity: Literal[False] = False
    automatic_allocation_performed: Literal[False] = False
    is_synthetic_data: bool = True


def _extract_patient_demands(patient: OptimizationPatient) -> Dict[str, int]:
    """Compute exact per-patient resource demands without double-counting."""
    extra = patient.additional_resource_requirements
    all_specs = set(patient.all_required_specialties)
    require_staff = bool(extra.require_staff_on_duty_for_specialties)
    require_critical_care_res = (SpecialtyName.CRITICAL_CARE in all_specs) and require_staff
    require_ed_staff = (SpecialtyName.EMERGENCY_CARE in all_specs) and require_staff

    general_beds = max(
        extra.min_available_general_beds,
        1 if patient.required_bed_type == BedType.GENERAL else 0,
    )
    icu_beds = max(
        extra.min_available_icu_beds,
        1 if (patient.required_bed_type == BedType.ICU or patient.requires_icu or require_critical_care_res) else 0,
    )
    emergency_beds = max(
        extra.min_available_emergency_beds,
        1 if patient.required_bed_type == BedType.EMERGENCY else 0,
    )
    ventilators = max(
        extra.min_available_ventilators,
        1 if (patient.requires_ventilator or require_critical_care_res) else 0,
    )
    doctors = max(
        extra.min_emergency_doctors,
        1 if require_ed_staff else 0,
    )
    nurses = int(extra.min_nurses)
    emergency_teams = max(
        extra.min_emergency_teams,
        1 if (extra.requires_emergency_team or require_ed_staff) else 0,
    )

    demands: Dict[str, int] = {
        "general_beds": general_beds,
        "icu_beds": icu_beds,
        "emergency_beds": emergency_beds,
        "ventilators": ventilators,
        "doctors": doctors,
        "nurses": nurses,
        "emergency_teams": emergency_teams,
        "cardiologists_on_duty": 0,
        "neurologists_on_duty": 0,
        "orthopaedic_specialists_on_duty": 0,
        "trauma_specialists_on_duty": 0,
    }
    if require_staff:
        for spec, res_name in _SPECIALTY_TO_SPECIALIST_RESOURCE.items():
            if spec in all_specs:
                demands[res_name] = 1
    return demands


def _validate_and_read_hospital_capacities(
    hospital: OptimizationHospital,
) -> Tuple[Dict[str, int], List[str]]:
    """Read all 11 resource counts strictly; reject missing, bool, non-int, or negative values."""
    errors: List[str] = []
    caps: Dict[str, int] = {}
    spec_obj: Any = getattr(hospital, "available_specialists", None)

    for res_name, attr_name, is_spec in _HOSPITAL_RESOURCE_ATTRS:
        if is_spec:
            if spec_obj is None:
                errors.append(
                    f"MISSING_RESOURCE_OBJECT:{hospital.hospital_id}:available_specialists"
                )
                caps[res_name] = 0
                continue
            val = getattr(spec_obj, attr_name, None)
        else:
            val = getattr(hospital, attr_name, None)

        if val is None:
            errors.append(f"MISSING_RESOURCE:{hospital.hospital_id}:{res_name}")
            caps[res_name] = 0
        elif isinstance(val, bool) or not isinstance(val, int):
            errors.append(f"INVALID_RESOURCE_TYPE:{hospital.hospital_id}:{res_name}:{val!r}")
            caps[res_name] = 0
        elif val < 0:
            errors.append(f"NEGATIVE_RESOURCE_CAPACITY:{hospital.hospital_id}:{res_name}:{val}")
            caps[res_name] = 0
        else:
            caps[res_name] = val

    return caps, errors


def build_resource_constraints(request: OptimizationRequest) -> ResourceConstraintReport:
    """Build deterministic hospital capacity, eligibility, and shared-resource constraints.

    Accepts a validated ``OptimizationRequest`` (also defensively validates tampered
    in-memory fields such as missing/negative capacities, stale timestamps, or
    restricted-hospital violations).
    """
    if not isinstance(request, OptimizationRequest):
        raise TypeError(f"Expected OptimizationRequest, got {type(request).__name__}.")

    validation_errors: List[str] = []
    warnings: List[str] = [
        "SYNTHETIC_DATA_ONLY: Hospital capacities are simulated unless explicitly confirmed by live feeds.",
        "NO_FORECAST_USED_AS_CAPACITY: Forecasted occupancy/demand is strictly excluded from capacity constraints.",
        "CONSTRAINT_PREPARATION_ONLY: No CP-SAT solver run or automatic patient allocation was performed.",
    ]

    req_ts = request.request_timestamp_utc.astimezone(timezone.utc)
    max_staleness = float(request.max_resource_staleness_minutes)
    any_synthetic = False

    # 1. Build hospital capacity constraints (sorted deterministically by hospital_id)
    sorted_hospitals = sorted(request.hospitals, key=lambda h: h.hospital_id)
    hospital_constraints: List[HospitalCapacityConstraint] = []
    hospital_cap_map: Dict[str, HospitalCapacityConstraint] = {}

    for hosp in sorted_hospitals:
        hid = hosp.hospital_id
        if hosp.is_synthetic:
            any_synthetic = True
        if hosp.forecast_used_as_capacity is not False:
            validation_errors.append(f"FORECAST_USED_AS_CAPACITY_VIOLATION:{hid}")

        caps, cap_errors = _validate_and_read_hospital_capacities(hosp)
        validation_errors.extend(cap_errors)

        res_ts = getattr(hosp, "resource_timestamp_utc", None)
        if res_ts is None or res_ts.tzinfo is None:
            validation_errors.append(f"MISSING_OR_NAIVE_RESOURCE_TIMESTAMP:{hid}")
            age_min = 0.0
        else:
            age_min = (req_ts - res_ts.astimezone(timezone.utc)).total_seconds() / 60.0
            if age_min < 0:
                validation_errors.append(
                    f"FUTURE_RESOURCE_TIMESTAMP:{hid}:{res_ts.astimezone(timezone.utc).isoformat()}"
                )
                age_min = 0.0
            elif age_min > max_staleness:
                validation_errors.append(
                    f"STALE_RESOURCE_DATA:{hid}:age={age_min:.2f}min>max={max_staleness:.0f}min"
                )

        op_status = hosp.operating_status
        cap_factor = float(hosp.dispatch_capacity_factor)
        is_restricted = op_status == "Temporarily Limited"

        if op_status == "Completely Unavailable":
            accepts = False
            if cap_factor != 0.0 or any(v != 0 for v in caps.values()):
                validation_errors.append(f"UNAVAILABLE_HOSPITAL_HAS_NONZERO_CAPACITY:{hid}")
        elif op_status == "Temporarily Limited":
            accepts = True
            if cap_factor > 0.50:
                validation_errors.append(
                    f"TEMPORARILY_LIMITED_CAP_EXCEEDED:{hid}:factor={cap_factor:.2f}>0.50"
                )
            else:
                warnings.append(
                    f"TEMPORARILY_LIMITED_DISPATCH_RESTRICTION:{hid}:dispatch_capacity_factor={cap_factor:.2f}"
                )
        elif op_status == "Operational":
            accepts = True
        else:
            accepts = False
            validation_errors.append(f"UNKNOWN_OPERATING_STATUS:{hid}:{op_status}")

        h_constraint = HospitalCapacityConstraint(
            hospital_id=hid,
            operating_status=op_status,
            dispatch_capacity_factor=cap_factor,
            accepts_assignments=accepts,
            is_restricted=is_restricted,
            capacities=caps,
            resource_age_minutes=round(age_min, 4),
            is_synthetic=bool(hosp.is_synthetic),
        )
        hospital_constraints.append(h_constraint)
        hospital_cap_map[hid] = h_constraint

    # 2. Build patient eligibility constraints & rejected (patient, hospital) pairs
    sorted_patients = sorted(request.patients, key=lambda p: p.emergency_id)
    patient_constraints: List[PatientEligibilityConstraint] = []
    rejected_pairs: List[RejectedPatientHospitalPair] = []
    # Track feasible demands: (hospital_id, resource_name) -> {emergency_id: demand}
    shared_demands: Dict[Tuple[str, str], Dict[str, int]] = {}

    for pat in sorted_patients:
        demands = _extract_patient_demands(pat)
        declared_compat = sorted(pat.compatible_hospital_ids)
        declared_set = set(declared_compat)
        feasible_hids: List[str] = []

        for h_constraint in hospital_constraints:
            hid = h_constraint.hospital_id
            pair_reasons: List[str] = []

            if hid not in declared_set:
                pair_reasons.append("INCOMPATIBLE_PATIENT_HOSPITAL_PAIR")
            if not h_constraint.accepts_assignments:
                pair_reasons.append(f"HOSPITAL_NOT_ACCEPTING_ASSIGNMENTS:{h_constraint.operating_status}")
            for res_name in RESOURCE_NAMES:
                req_qty = demands[res_name]
                avail_qty = h_constraint.capacities[res_name]
                if req_qty > avail_qty:
                    pair_reasons.append(
                        f"INSUFFICIENT_CAPACITY:{res_name}:{avail_qty}<{req_qty}"
                    )

            if pair_reasons:
                rejected_pairs.append(
                    RejectedPatientHospitalPair(
                        emergency_id=pat.emergency_id,
                        patient_id=pat.patient_id,
                        hospital_id=hid,
                        reasons=pair_reasons,
                    )
                )
            else:
                feasible_hids.append(hid)
                for res_name in RESOURCE_NAMES:
                    req_qty = demands[res_name]
                    if req_qty > 0:
                        shared_demands.setdefault((hid, res_name), {})[pat.emergency_id] = req_qty

        if not feasible_hids:
            warnings.append(
                f"NO_FEASIBLE_HOSPITAL_FOR_PATIENT:{pat.emergency_id}"
            )

        patient_constraints.append(
            PatientEligibilityConstraint(
                patient_id=pat.patient_id,
                emergency_id=pat.emergency_id,
                required_specialty=pat.required_specialty.value,
                all_required_specialties=[s.value for s in pat.all_required_specialties],
                required_bed_type=pat.required_bed_type.value,
                requires_icu=pat.requires_icu,
                requires_ventilator=pat.requires_ventilator,
                resource_demands=demands,
                declared_compatible_hospital_ids=declared_compat,
                feasible_hospital_ids=feasible_hids,
                has_at_least_one_feasible_hospital=(len(feasible_hids) > 0),
            )
        )

    # 3. Build shared-resource linear inequalities sorted deterministically
    shared_constraints: List[SharedResourceConstraint] = []
    for (hid, res_name) in sorted(shared_demands.keys()):
        demand_map = dict(sorted(shared_demands[(hid, res_name)].items()))
        cap = hospital_cap_map[hid].capacities[res_name]
        total_demand = sum(demand_map.values())
        is_contended = total_demand > cap
        if is_contended:
            warnings.append(
                f"RESOURCE_CONTENTION:{hid}:{res_name}:total_demand={total_demand}>capacity={cap}"
            )
        shared_constraints.append(
            SharedResourceConstraint(
                constraint_id=f"{hid}__{res_name}",
                hospital_id=hid,
                resource_name=res_name,
                capacity=cap,
                patient_demands=demand_map,
                total_unconstrained_demand=total_demand,
                is_contended=is_contended,
            )
        )

    validation_errors_sorted = sorted(dict.fromkeys(validation_errors))
    warnings_sorted = list(dict.fromkeys(warnings))
    is_feasible_input = len(validation_errors_sorted) == 0

    return ResourceConstraintReport(
        optimization_id=request.optimization_id,
        hospital_capacity_constraints=hospital_constraints,
        patient_eligibility_constraints=patient_constraints,
        shared_resource_constraints=shared_constraints,
        rejected_patient_hospital_pairs=rejected_pairs,
        validation_errors=validation_errors_sorted,
        warnings=warnings_sorted,
        is_feasible_input=is_feasible_input,
        is_synthetic_data=any_synthetic,
    )
