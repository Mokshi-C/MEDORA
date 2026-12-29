"""Phase 4 Step 4.3: Hard-constraint Medical Compatibility Engine.

Evaluates each hospital in a validated ``Phase3HospitalSnapshot`` against a
``PatientDispatchRequest`` using strictly binary hard constraints.

Safety guarantees:
- NO weighted scoring or soft overrides of mandatory medical constraints.
- NO use of ``forecast_t_plus_3h`` (predicted occupancy) as available capacity.
- NO treating synthetic data as confirmed live hospital availability.
- Missing, null, unknown, negative, or unverified required resource fields NEVER
  default to available — they fail the check and mark the hospital INELIGIBLE.
- Stale or mismatched Phase 3 snapshots are rejected outright.
- NO distance calculation, NO ranking, NO OR-Tools, NO automatic dispatch.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hospital_intelligence_agent.config import (
    OPERATING_STATUSES,
    RESOURCE_STATUSES,
    SPECIALTY_CAPABILITY_COLUMN,
    SPECIALTY_STAFF_REQUIREMENTS,
)

from .phase3_bridge import ExtractedHospitalEntry, Phase3HospitalSnapshot
from .schemas import BedType, PatientDispatchRequest

CompatibilityStatus = Literal["COMPATIBLE", "COMPATIBLE_RESTRICTED", "INELIGIBLE"]
CheckOutcome = Literal["PASS", "FAIL", "UNKNOWN_OR_MISSING"]


class CompatibilityError(ValueError):
    """Base exception for medical compatibility evaluation errors."""


class StaleCompatibilityDataError(CompatibilityError):
    """Raised when the supplied Phase 3 snapshot or resource data is stale or future-dated."""


class RequestSnapshotMismatchError(CompatibilityError):
    """Raised when the Phase 3 snapshot does not correspond to the patient request."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CheckDetail(_StrictModel):
    """Structured outcome for one individual hard medical or resource check."""

    check_name: str
    category: Literal[
        "operating_status",
        "resource_freshness_validity",
        "specialty_capability",
        "specialist_availability",
        "bed_availability",
        "icu_availability",
        "ventilator_availability",
        "additional_resource",
        "capacity_restriction",
    ]
    required_value: str
    observed_value: str
    passed: bool
    status: CheckOutcome
    detail: str


class HospitalCompatibilityResult(_StrictModel):
    """Binary compatibility verdict for a single hospital (no scoring)."""

    hospital_id: str
    operating_status: str
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    is_medically_compatible: bool
    compatibility_status: CompatibilityStatus
    passed_checks: List[str] = Field(default_factory=list)
    failed_checks: List[str] = Field(default_factory=list)
    rejection_reasons: List[str] = Field(default_factory=list)
    resource_check_details: List[CheckDetail] = Field(default_factory=list)
    is_synthetic_data: Literal[True] = True
    is_confirmed_live_availability: Literal[False] = False
    forecast_used_for_compatibility: Literal[False] = False

    @model_validator(mode="after")
    def _enforce_hard_constraint_verdict(self) -> "HospitalCompatibilityResult":
        if self.failed_checks or self.rejection_reasons:
            if self.is_medically_compatible or self.compatibility_status != "INELIGIBLE":
                raise ValueError(
                    f"Hospital {self.hospital_id} has failed checks/rejections and MUST be INELIGIBLE."
                )
        if self.operating_status == "Completely Unavailable":
            if self.is_medically_compatible or self.compatibility_status != "INELIGIBLE":
                raise ValueError(
                    f"Completely Unavailable hospital {self.hospital_id} MUST be INELIGIBLE."
                )
        if not self.is_medically_compatible and self.compatibility_status != "INELIGIBLE":
            raise ValueError("Incompatible hospital must have compatibility_status='INELIGIBLE'.")
        if self.is_medically_compatible and self.compatibility_status == "INELIGIBLE":
            raise ValueError("Compatible hospital cannot have compatibility_status='INELIGIBLE'.")
        return self


class MedicalCompatibilityReport(_StrictModel):
    """Structured machine-readable output of Step 4.3 for downstream dispatch stages."""

    patient_id: str
    emergency_id: str
    request_timestamp_utc: datetime
    report_as_of_timestamp_utc: datetime
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    forecast_used_for_compatibility: Literal[False] = False
    weighted_scoring_used: Literal[False] = False
    automatic_dispatch_performed: Literal[False] = False
    synthetic_data_warnings: List[str]
    total_evaluated: int = Field(ge=0)
    compatible_count: int = Field(ge=0)
    compatible_restricted_count: int = Field(ge=0)
    ineligible_count: int = Field(ge=0)
    compatible_hospital_ids: List[str]
    compatible_restricted_hospital_ids: List[str]
    ineligible_hospital_ids: List[str]
    results: List[HospitalCompatibilityResult]


def _safe_nonneg_int(obj: Any, field_name: str) -> Tuple[Optional[int], bool]:
    """Read an integer resource count strictly; reject None, bool, float, or negative."""
    if not hasattr(obj, field_name):
        return None, False
    val = getattr(obj, field_name)
    if val is None or isinstance(val, bool) or not isinstance(val, int) or val < 0:
        return None, False
    return val, True


def _safe_bool(obj: Any, field_name: str) -> Tuple[Optional[bool], bool]:
    """Read a boolean capability flag strictly; reject missing or non-bool values."""
    if not hasattr(obj, field_name):
        return None, False
    val = getattr(obj, field_name)
    if not isinstance(val, bool):
        return None, False
    return val, True


def _validate_snapshot_preconditions(
    request: PatientDispatchRequest,
    snapshot: Phase3HospitalSnapshot,
    max_report_age_minutes: Optional[int],
    max_resource_staleness_minutes: Optional[int],
) -> None:
    if not isinstance(request, PatientDispatchRequest):
        raise TypeError(f"Expected PatientDispatchRequest, got {type(request).__name__}.")
    if not isinstance(snapshot, Phase3HospitalSnapshot):
        raise TypeError(f"Expected Phase3HospitalSnapshot, got {type(snapshot).__name__}.")

    if snapshot.patient_id != request.patient_id or snapshot.emergency_id != request.emergency_id:
        raise RequestSnapshotMismatchError(
            f"Snapshot identity ({snapshot.patient_id}/{snapshot.emergency_id}) does not match "
            f"request ({request.patient_id}/{request.emergency_id})."
        )

    if snapshot.provenance.is_synthetic is not True or snapshot.provenance.is_live_hospital_data is not False:
        raise CompatibilityError(
            "Snapshot provenance must declare is_synthetic=True and is_live_hospital_data=False."
        )

    req_ts = request.request_timestamp_utc.astimezone(timezone.utc)
    as_of_ts = snapshot.freshness.report_as_of_timestamp_utc.astimezone(timezone.utc)
    allowed_report_age = (
        snapshot.freshness.max_report_age_minutes
        if max_report_age_minutes is None
        else max_report_age_minutes
    )
    allowed_res_age = (
        snapshot.freshness.max_resource_staleness_minutes
        if max_resource_staleness_minutes is None
        else max_resource_staleness_minutes
    )
    if allowed_report_age < 0 or allowed_res_age < 0:
        raise ValueError("Staleness limits must be >= 0 minutes.")

    report_age = (req_ts - as_of_ts).total_seconds() / 60.0
    if report_age < 0:
        raise StaleCompatibilityDataError(
            f"Phase 3 snapshot timestamp ({as_of_ts.isoformat()}) is after request timestamp "
            f"({req_ts.isoformat()}); future data cannot be used."
        )
    if report_age > float(allowed_report_age) or snapshot.freshness.report_age_minutes > float(allowed_report_age):
        raise StaleCompatibilityDataError(
            f"Phase 3 snapshot is stale (age={max(report_age, snapshot.freshness.report_age_minutes):.2f} min, "
            f"max allowed={allowed_report_age} min). Evaluation rejected."
        )
    if snapshot.freshness.max_hospital_resource_age_minutes > float(allowed_res_age):
        raise StaleCompatibilityDataError(
            f"Phase 3 snapshot contains stale hospital resource data "
            f"(max age={snapshot.freshness.max_hospital_resource_age_minutes:.2f} min, "
            f"max allowed={allowed_res_age} min). Evaluation rejected."
        )


def _evaluate_single_hospital(
    request: PatientDispatchRequest,
    entry: ExtractedHospitalEntry,
    max_resource_staleness_minutes: int,
) -> HospitalCompatibilityResult:
    """Evaluate all hard compatibility checks for one hospital entry.

    Intentionally never reads ``entry.forecast_t_plus_3h``.
    """
    hid = entry.hospital_id
    obs = entry.observed_dispatchable_resources
    specs = entry.profile.specialties
    assessment = entry.dispatch_assessment
    extra = request.additional_resource_requirements

    checks: List[CheckDetail] = []
    passed_checks: List[str] = []
    failed_checks: List[str] = []
    rejection_reasons: List[str] = []

    def record(
        check_name: str,
        category: CheckDetail.__annotations__["category"],  # type: ignore[valid-type]
        required_value: str,
        observed_value: str,
        status: CheckOutcome,
        detail: str,
        reason_code: Optional[str] = None,
    ) -> None:
        passed = status == "PASS"
        checks.append(
            CheckDetail(
                check_name=check_name,
                category=category,
                required_value=required_value,
                observed_value=observed_value,
                passed=passed,
                status=status,
                detail=detail,
            )
        )
        if passed:
            passed_checks.append(check_name)
        else:
            failed_checks.append(check_name)
            if reason_code:
                rejection_reasons.append(reason_code)

    # 1. Operational status hard check
    op_status = getattr(assessment, "operating_status", None)
    cap_factor = getattr(assessment, "dispatch_capacity_factor", None)
    if op_status not in OPERATING_STATUSES:
        record(
            "operating_status",
            "operating_status",
            "Operational or Temporarily Limited",
            str(op_status),
            "UNKNOWN_OR_MISSING",
            "Hospital operating status is missing or unrecognized.",
            "MISSING_OR_UNKNOWN_OPERATING_STATUS",
        )
    elif op_status == "Completely Unavailable":
        record(
            "operating_status",
            "operating_status",
            "Operational or Temporarily Limited",
            op_status,
            "FAIL",
            "Hospital is Completely Unavailable and excluded from dispatch.",
            "OPERATING_STATUS_COMPLETELY_UNAVAILABLE",
        )
    else:
        record(
            "operating_status",
            "operating_status",
            "Operational or Temporarily Limited",
            op_status,
            "PASS",
            f"Hospital operating status is {op_status}.",
        )

    # 2. Temporarily Limited 50% capacity cap check
    if op_status == "Temporarily Limited":
        pre_gen, pre_gen_ok = _safe_nonneg_int(obs, "pre_restriction_occupancy_available_general_beds")
        pre_icu, pre_icu_ok = _safe_nonneg_int(obs, "pre_restriction_occupancy_available_icu_beds")
        eff_gen, eff_gen_ok = _safe_nonneg_int(obs, "available_general_beds")
        eff_icu, eff_icu_ok = _safe_nonneg_int(obs, "available_icu_beds")
        cap_ok = (
            isinstance(cap_factor, (int, float))
            and not isinstance(cap_factor, bool)
            and cap_factor <= 0.50
            and pre_gen_ok
            and pre_icu_ok
            and eff_gen_ok
            and eff_icu_ok
            and eff_gen <= (pre_gen // 2)  # type: ignore[operator]
            and eff_icu <= (pre_icu // 2)  # type: ignore[operator]
        )
        if cap_ok:
            record(
                "temporarily_limited_dispatch_cap",
                "capacity_restriction",
                "factor <= 0.50 and beds <= floor(pre_restriction / 2)",
                f"factor={cap_factor}, gen={eff_gen}<={pre_gen // 2}, icu={eff_icu}<={pre_icu // 2}",  # type: ignore[operator]
                "PASS",
                "Temporarily Limited 50% dispatch restriction verified.",
            )
        else:
            record(
                "temporarily_limited_dispatch_cap",
                "capacity_restriction",
                "factor <= 0.50 and beds <= floor(pre_restriction / 2)",
                f"factor={cap_factor}, gen={eff_gen}/{pre_gen}, icu={eff_icu}/{pre_icu}",
                "FAIL",
                "Temporarily Limited hospital violates or lacks verified 50% dispatch cap.",
                "DISPATCH_CAP_RESTRICTION_VIOLATION",
            )

    # 3. Resource data freshness & validity check
    res_ts = getattr(obs, "resource_timestamp_utc", None)
    res_age = getattr(obs, "resource_age_minutes", None)
    res_status = getattr(obs, "resource_status", None)
    is_synth = getattr(obs, "is_synthetic", None)
    is_live = getattr(obs, "is_confirmed_live_availability", None)
    is_fc = getattr(obs, "is_forecast", None)
    req_ts = request.request_timestamp_utc.astimezone(timezone.utc)

    if res_ts is None or res_age is None or res_status is None:
        record(
            "resource_freshness_and_validity",
            "resource_freshness_validity",
            f"fresh (<= {max_resource_staleness_minutes} min), valid status, non-forecast",
            "missing timestamp/age/status",
            "UNKNOWN_OR_MISSING",
            "Required resource freshness metadata is missing or unverified.",
            "MISSING_OR_UNVERIFIED_RESOURCE_METADATA",
        )
    else:
        res_ts_utc = res_ts.astimezone(timezone.utc)
        computed_age = (req_ts - res_ts_utc).total_seconds() / 60.0
        effective_age = max(float(res_age), computed_age)
        if computed_age < 0 or effective_age > float(max_resource_staleness_minutes):
            record(
                "resource_freshness_and_validity",
                "resource_freshness_validity",
                f"0 <= age <= {max_resource_staleness_minutes} min",
                f"age={effective_age:.2f} min",
                "FAIL",
                "Hospital resource data is stale or future-dated relative to request timestamp.",
                "STALE_OR_FUTURE_RESOURCE_DATA",
            )
        elif res_status not in RESOURCE_STATUSES or res_status == "Unavailable":
            record(
                "resource_freshness_and_validity",
                "resource_freshness_validity",
                "Available, Limited, or Critical",
                str(res_status),
                "FAIL",
                f"Hospital resource_status is '{res_status}'.",
                f"INVALID_OR_UNAVAILABLE_RESOURCE_STATUS:{res_status}",
            )
        elif is_synth is not True or is_live is not False or is_fc is not False:
            record(
                "resource_freshness_and_validity",
                "resource_freshness_validity",
                "is_synthetic=True, is_confirmed_live=False, is_forecast=False",
                f"is_synthetic={is_synth}, is_confirmed_live={is_live}, is_forecast={is_fc}",
                "FAIL",
                "Resource provenance flags invalid or forecast confused with observed resources.",
                "INVALID_RESOURCE_PROVENANCE_FLAGS",
            )
        else:
            record(
                "resource_freshness_and_validity",
                "resource_freshness_validity",
                f"0 <= age <= {max_resource_staleness_minutes} min, valid status",
                f"age={effective_age:.2f} min, status={res_status}",
                "PASS",
                "Simulated resource snapshot is fresh and structurally valid (not live confirmed data).",
            )

    # 4. Required specialty support & required specialist/resource availability
    for spec in request.all_required_specialties:
        spec_val = spec.value
        cap_col = SPECIALTY_CAPABILITY_COLUMN[spec_val]
        offered, offered_ok = _safe_bool(specs, cap_col)
        if not offered_ok:
            record(
                f"specialty_support:{spec_val}",
                "specialty_capability",
                f"{cap_col}=True",
                f"{cap_col}={getattr(specs, cap_col, None)!r}",
                "UNKNOWN_OR_MISSING",
                f"Specialty capability field '{cap_col}' is missing or invalid.",
                f"MISSING_OR_UNVERIFIED_SPECIALTY:{spec_val}",
            )
            continue
        if not offered:
            record(
                f"specialty_support:{spec_val}",
                "specialty_capability",
                f"{cap_col}=True",
                f"{cap_col}=False",
                "FAIL",
                f"Hospital does not offer required specialty '{spec_val}'.",
                f"MISSING_REQUIRED_SPECIALTY:{spec_val}",
            )
            continue

        record(
            f"specialty_support:{spec_val}",
            "specialty_capability",
            f"{cap_col}=True",
            f"{cap_col}=True",
            "PASS",
            f"Hospital supports required specialty '{spec_val}'.",
        )

        if extra.require_staff_on_duty_for_specialties:
            for res_col in SPECIALTY_STAFF_REQUIREMENTS[spec_val]:
                count, ok = _safe_nonneg_int(obs, res_col)
                if not ok:
                    record(
                        f"specialist_availability:{spec_val}:{res_col}",
                        "specialist_availability",
                        f"{res_col} >= 1",
                        f"{res_col}={getattr(obs, res_col, None)!r}",
                        "UNKNOWN_OR_MISSING",
                        f"Required specialty resource '{res_col}' is missing or invalid.",
                        f"MISSING_OR_UNVERIFIED_RESOURCE:{res_col}",
                    )
                elif count < 1:  # type: ignore[operator]
                    record(
                        f"specialist_availability:{spec_val}:{res_col}",
                        "specialist_availability",
                        f"{res_col} >= 1",
                        f"{res_col}={count}",
                        "FAIL",
                        f"Required specialty resource '{res_col}' is unavailable (0).",
                        f"NO_REQUIRED_SPECIALTY_RESOURCE:{spec_val}:{res_col}",
                    )
                else:
                    record(
                        f"specialist_availability:{spec_val}:{res_col}",
                        "specialist_availability",
                        f"{res_col} >= 1",
                        f"{res_col}={count}",
                        "PASS",
                        f"Required specialty resource '{res_col}' available ({count}).",
                    )

    # 5. Required bed type availability
    bed_field_map = {
        BedType.GENERAL: ("available_general_beds", max(1, extra.min_available_general_beds)),
        BedType.ICU: ("available_icu_beds", max(1, extra.min_available_icu_beds)),
        BedType.EMERGENCY: ("available_emergency_beds", max(1, extra.min_available_emergency_beds)),
    }
    req_bed_col, req_bed_min = bed_field_map[request.required_bed_type]
    bed_count, bed_ok = _safe_nonneg_int(obs, req_bed_col)
    if not bed_ok:
        record(
            f"required_bed_type:{request.required_bed_type.value}",
            "bed_availability",
            f"{req_bed_col} >= {req_bed_min}",
            f"{req_bed_col}={getattr(obs, req_bed_col, None)!r}",
            "UNKNOWN_OR_MISSING",
            f"Required bed availability field '{req_bed_col}' is missing or invalid.",
            f"MISSING_OR_UNVERIFIED_RESOURCE:{req_bed_col}",
        )
    elif bed_count < req_bed_min:  # type: ignore[operator]
        record(
            f"required_bed_type:{request.required_bed_type.value}",
            "bed_availability",
            f"{req_bed_col} >= {req_bed_min}",
            f"{req_bed_col}={bed_count}",
            "FAIL",
            f"Insufficient {request.required_bed_type.value} beds ({bed_count} < {req_bed_min}).",
            f"INSUFFICIENT_BED_TYPE:{request.required_bed_type.value}:{bed_count}<{req_bed_min}",
        )
    else:
        record(
            f"required_bed_type:{request.required_bed_type.value}",
            "bed_availability",
            f"{req_bed_col} >= {req_bed_min}",
            f"{req_bed_col}={bed_count}",
            "PASS",
            f"Sufficient {request.required_bed_type.value} beds available ({bed_count} >= {req_bed_min}).",
        )

    # 6. Required ICU availability check
    if request.requires_icu:
        icu_min = max(1, extra.min_available_icu_beds)
        icu_count, icu_ok = _safe_nonneg_int(obs, "available_icu_beds")
        if not icu_ok:
            record(
                "required_icu_availability",
                "icu_availability",
                f"available_icu_beds >= {icu_min}",
                f"available_icu_beds={getattr(obs, 'available_icu_beds', None)!r}",
                "UNKNOWN_OR_MISSING",
                "ICU availability count is missing or invalid.",
                "MISSING_OR_UNVERIFIED_RESOURCE:available_icu_beds",
            )
        elif icu_count < icu_min:  # type: ignore[operator]
            record(
                "required_icu_availability",
                "icu_availability",
                f"available_icu_beds >= {icu_min}",
                f"available_icu_beds={icu_count}",
                "FAIL",
                f"Insufficient available ICU beds ({icu_count} < {icu_min}).",
                f"ICU_UNAVAILABLE:{icu_count}<{icu_min}",
            )
        else:
            record(
                "required_icu_availability",
                "icu_availability",
                f"available_icu_beds >= {icu_min}",
                f"available_icu_beds={icu_count}",
                "PASS",
                f"Available ICU beds meet requirement ({icu_count} >= {icu_min}).",
            )

    # 7. Required ventilator availability check (requires offers_critical_care + ventilators)
    if request.requires_ventilator:
        cc_offered, cc_ok = _safe_bool(specs, "offers_critical_care")
        if not cc_ok:
            record(
                "ventilator_critical_care_support",
                "ventilator_availability",
                "offers_critical_care=True",
                f"offers_critical_care={getattr(specs, 'offers_critical_care', None)!r}",
                "UNKNOWN_OR_MISSING",
                "Critical care capability flag is missing or invalid.",
                "MISSING_OR_UNVERIFIED_SPECIALTY:critical_care",
            )
        elif not cc_offered:
            record(
                "ventilator_critical_care_support",
                "ventilator_availability",
                "offers_critical_care=True",
                "offers_critical_care=False",
                "FAIL",
                "Ventilator support requires critical care capability.",
                "MISSING_REQUIRED_SPECIALTY:critical_care_for_ventilator",
            )
        else:
            record(
                "ventilator_critical_care_support",
                "ventilator_availability",
                "offers_critical_care=True",
                "offers_critical_care=True",
                "PASS",
                "Hospital offers critical care required for ventilator support.",
            )

        vent_min = max(1, extra.min_available_ventilators)
        vent_count, vent_ok = _safe_nonneg_int(obs, "available_ventilators")
        if not vent_ok:
            record(
                "required_ventilator_availability",
                "ventilator_availability",
                f"available_ventilators >= {vent_min}",
                f"available_ventilators={getattr(obs, 'available_ventilators', None)!r}",
                "UNKNOWN_OR_MISSING",
                "Ventilator availability count is missing or invalid.",
                "MISSING_OR_UNVERIFIED_RESOURCE:available_ventilators",
            )
        elif vent_count < vent_min:  # type: ignore[operator]
            record(
                "required_ventilator_availability",
                "ventilator_availability",
                f"available_ventilators >= {vent_min}",
                f"available_ventilators={vent_count}",
                "FAIL",
                f"Insufficient available ventilators ({vent_count} < {vent_min}).",
                f"VENTILATOR_UNAVAILABLE:{vent_count}<{vent_min}",
            )
        else:
            record(
                "required_ventilator_availability",
                "ventilator_availability",
                f"available_ventilators >= {vent_min}",
                f"available_ventilators={vent_count}",
                "PASS",
                f"Available ventilators meet requirement ({vent_count} >= {vent_min}).",
            )

    # 8. Additional explicit resource minimums
    additional_checks = [
        ("available_general_beds", extra.min_available_general_beds),
        ("available_icu_beds", extra.min_available_icu_beds),
        ("available_emergency_beds", extra.min_available_emergency_beds),
        ("available_ventilators", extra.min_available_ventilators),
        ("emergency_doctors_on_duty", extra.min_emergency_doctors),
        ("nurses_on_duty", extra.min_nurses),
        (
            "emergency_teams_available",
            max(extra.min_emergency_teams, 1 if extra.requires_emergency_team else 0),
        ),
    ]
    for field_name, required_min in additional_checks:
        if required_min <= 0:
            continue
        val, ok = _safe_nonneg_int(obs, field_name)
        if not ok:
            record(
                f"additional_resource:{field_name}",
                "additional_resource",
                f"{field_name} >= {required_min}",
                f"{field_name}={getattr(obs, field_name, None)!r}",
                "UNKNOWN_OR_MISSING",
                f"Required resource field '{field_name}' is missing or invalid.",
                f"MISSING_OR_UNVERIFIED_RESOURCE:{field_name}",
            )
        elif val < required_min:  # type: ignore[operator]
            record(
                f"additional_resource:{field_name}",
                "additional_resource",
                f"{field_name} >= {required_min}",
                f"{field_name}={val}",
                "FAIL",
                f"Insufficient '{field_name}' ({val} < {required_min}).",
                f"INSUFFICIENT_RESOURCE:{field_name}:{val}<{required_min}",
            )
        else:
            record(
                f"additional_resource:{field_name}",
                "additional_resource",
                f"{field_name} >= {required_min}",
                f"{field_name}={val}",
                "PASS",
                f"Resource '{field_name}' meets minimum ({val} >= {required_min}).",
            )

    # Deduplicate rejection reasons while preserving order.
    dedup_reasons = list(dict.fromkeys(rejection_reasons))
    is_compatible = (len(failed_checks) == 0) and (len(dedup_reasons) == 0)
    if not is_compatible:
        status: CompatibilityStatus = "INELIGIBLE"
    elif op_status == "Temporarily Limited":
        status = "COMPATIBLE_RESTRICTED"
    else:
        status = "COMPATIBLE"

    return HospitalCompatibilityResult(
        hospital_id=hid,
        operating_status=str(op_status),
        dispatch_capacity_factor=float(cap_factor) if isinstance(cap_factor, (int, float)) and not isinstance(cap_factor, bool) else 0.0,
        is_medically_compatible=is_compatible,
        compatibility_status=status,
        passed_checks=passed_checks,
        failed_checks=failed_checks,
        rejection_reasons=dedup_reasons,
        resource_check_details=checks,
    )


def evaluate_medical_compatibility(
    request: PatientDispatchRequest,
    snapshot: Phase3HospitalSnapshot,
    max_report_age_minutes: Optional[int] = None,
    max_resource_staleness_minutes: Optional[int] = None,
    evaluate_all_snapshot_hospitals: bool = True,
) -> MedicalCompatibilityReport:
    """Evaluate hard medical and resource compatibility for hospitals in ``snapshot``.

    Args:
        request: Validated clinician-confirmed ``PatientDispatchRequest``.
        snapshot: Validated ``Phase3HospitalSnapshot`` from ``phase3_bridge``.
        max_report_age_minutes: Optional stricter/custom report staleness limit.
        max_resource_staleness_minutes: Optional stricter/custom resource staleness limit.
        evaluate_all_snapshot_hospitals: When ``True`` (default), evaluates every unique
            hospital in ``eligible_hospitals + excluded_hospitals`` so excluded and
            unavailable hospitals receive explicit ``INELIGIBLE`` audit verdicts.
            When ``False``, evaluates only ``snapshot.eligible_hospitals``.
    """
    _validate_snapshot_preconditions(
        request=request,
        snapshot=snapshot,
        max_report_age_minutes=max_report_age_minutes,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
    )
    eff_res_staleness = (
        snapshot.freshness.max_resource_staleness_minutes
        if max_resource_staleness_minutes is None
        else max_resource_staleness_minutes
    )

    # Collect unique hospital entries deterministically sorted by hospital_id.
    entries_by_id: Dict[str, ExtractedHospitalEntry] = {}
    source_entries = (
        [*snapshot.eligible_hospitals, *snapshot.excluded_hospitals]
        if evaluate_all_snapshot_hospitals
        else list(snapshot.eligible_hospitals)
    )
    for entry in source_entries:
        entries_by_id[entry.hospital_id] = entry

    results: List[HospitalCompatibilityResult] = [
        _evaluate_single_hospital(request, entries_by_id[hid], eff_res_staleness)
        for hid in sorted(entries_by_id.keys())
    ]

    compatible_ids = [r.hospital_id for r in results if r.is_medically_compatible]
    restricted_ids = [r.hospital_id for r in results if r.compatibility_status == "COMPATIBLE_RESTRICTED"]
    ineligible_ids = [r.hospital_id for r in results if not r.is_medically_compatible]

    warnings = [
        "SYNTHETIC DEMONSTRATION DATA ONLY: Resource counts and hospital capabilities are simulated, NOT confirmed live hospital availability.",
        "ML occupancy/demand forecasts (forecast_t_plus_3h) were NOT used to evaluate or override medical compatibility.",
        "Binary hard-constraint evaluation only: no weighted scoring, ranking, distance calculation, OR-Tools optimization, or automatic dispatch was performed.",
    ]
    if not compatible_ids:
        warnings.append(
            "NO_COMPATIBLE_HOSPITALS: Zero hospitals satisfied all mandatory medical and resource requirements."
        )

    return MedicalCompatibilityReport(
        patient_id=request.patient_id,
        emergency_id=request.emergency_id,
        request_timestamp_utc=request.request_timestamp_utc,
        report_as_of_timestamp_utc=snapshot.freshness.report_as_of_timestamp_utc,
        synthetic_data_warnings=warnings,
        total_evaluated=len(results),
        compatible_count=len(compatible_ids),
        compatible_restricted_count=len(restricted_ids),
        ineligible_count=len(ineligible_ids),
        compatible_hospital_ids=compatible_ids,
        compatible_restricted_hospital_ids=restricted_ids,
        ineligible_hospital_ids=ineligible_ids,
        results=results,
    )
