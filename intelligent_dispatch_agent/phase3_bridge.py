"""Integration bridge between MediFlow Phase 4 and Phase 3 (Hospital Intelligence Agent).

Responsibilities:
- Convert a validated ``PatientDispatchRequest`` into Phase 3's exact
  ``DispatchRequestConstraints`` using ``to_phase3_constraints_dict()``.
- Optionally invoke ``HospitalIntelligenceAgent.generate_snapshot()`` read-only,
  or consume a previously exported ``HospitalIntelligenceReport`` JSON/dict/object.
- Validate report structure using Phase 3's actual Pydantic schema (no invented fields).
- Enforce strict data freshness checks so historical/stale reports are rejected
  rather than treated as current live availability.
- Preserve hard separation between ``observed_dispatchable_resources`` and
  ``forecast_t_plus_3h`` (never treating predictions as confirmed availability).
- Extract eligible, restricted, unavailable, and excluded hospital records safely.

Explicit non-goals for Step 4.2:
- No hospital ranking.
- No distance calculations.
- No OR-Tools optimization.
- No automatic patient allocation or dispatch.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Literal, Mapping, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.config import (
    EXPECTED_HOSPITAL_COUNT,
    EXPECTED_HOSPITAL_IDS,
    SPECIALTY_CAPABILITY_COLUMN,
    SPECIALTY_STAFF_REQUIREMENTS,
)
from hospital_intelligence_agent.schemas import (
    DataProvenance,
    DispatchAssessment,
    DispatchRequestConstraints as Phase3Constraints,
    ForecastTPlus3H,
    HospitalIntelligenceRecord,
    HospitalIntelligenceReport,
    HospitalProfile,
    ObservedDispatchableResources,
)

from .schemas import PatientDispatchRequest

ReportSource = Union[HospitalIntelligenceReport, Mapping[str, object], str, Path]

DEFAULT_MAX_REPORT_AGE_MINUTES = 0
DEFAULT_MAX_RESOURCE_STALENESS_MINUTES = 0


class Phase3IntegrationError(ValueError):
    """Base error for Phase 4 ↔ Phase 3 integration failures."""


class InvalidHospitalReportError(Phase3IntegrationError):
    """Raised when a Phase 3 report is malformed, incomplete, or contract-incompatible."""


class StaleHospitalReportError(Phase3IntegrationError):
    """Raised when a Phase 3 report or its hospital resource data is stale or from the future."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DataFreshnessInfo(_StrictModel):
    """Audit metadata describing report and per-hospital resource freshness."""

    request_timestamp_utc: datetime
    report_as_of_timestamp_utc: datetime
    report_generated_at_utc: datetime
    report_age_minutes: float = Field(ge=0.0)
    max_report_age_minutes: int = Field(ge=0)
    max_hospital_resource_age_minutes: float = Field(ge=0.0)
    max_resource_staleness_minutes: int = Field(ge=0)
    is_synthetic: Literal[True] = True
    is_live_hospital_data: Literal[False] = False


class ExtractedHospitalEntry(_StrictModel):
    """Typed wrapper around an unmodified Phase 3 ``HospitalIntelligenceRecord``."""

    hospital_id: str
    profile: HospitalProfile
    dispatch_assessment: DispatchAssessment
    observed_dispatchable_resources: ObservedDispatchableResources
    forecast_t_plus_3h: ForecastTPlus3H
    is_eligible_for_request: bool
    is_restricted: bool
    is_unavailable: bool
    bridge_exclusion_reasons: List[str] = Field(default_factory=list)


class Phase3HospitalSnapshot(_StrictModel):
    """Validated Phase 3 hospital intelligence packaged for subsequent Phase 4 steps."""

    patient_id: str
    emergency_id: str
    request_timestamp_utc: datetime
    constraints_passed: Phase3Constraints
    freshness: DataFreshnessInfo
    provenance: DataProvenance
    constraints_matched_in_report: bool
    model_caveats: List[str]
    safety_notices: List[str]
    automatic_dispatch_performed: Literal[False] = False
    forecast_used_as_confirmed_availability: Literal[False] = False
    total_hospitals: int
    eligible_hospital_ids: List[str]
    restricted_hospital_ids: List[str]
    unavailable_hospital_ids: List[str]
    excluded_hospital_ids: List[str]
    eligible_hospitals: List[ExtractedHospitalEntry]
    restricted_hospitals: List[ExtractedHospitalEntry]
    unavailable_hospitals: List[ExtractedHospitalEntry]
    excluded_hospitals: List[ExtractedHospitalEntry]


def convert_request_to_phase3_constraints(
    request: PatientDispatchRequest,
) -> Phase3Constraints:
    """Convert a ``PatientDispatchRequest`` to Phase 3 ``DispatchRequestConstraints``.

    Strictly delegates field construction to ``request.to_phase3_constraints_dict()``.
    """
    if not isinstance(request, PatientDispatchRequest):
        raise TypeError(
            f"Expected PatientDispatchRequest, got {type(request).__name__}."
        )
    constraints_dict = request.to_phase3_constraints_dict()
    try:
        return Phase3Constraints.model_validate(constraints_dict)
    except ValidationError as exc:
        raise InvalidHospitalReportError(
            f"Converted request constraints failed Phase 3 schema validation: {exc}"
        ) from exc


def load_and_validate_phase3_report(
    report_source: ReportSource,
) -> HospitalIntelligenceReport:
    """Load and strictly validate a Phase 3 report against its actual Pydantic schema."""
    try:
        if isinstance(report_source, HospitalIntelligenceReport):
            # Re-validate via model_dump to catch tampered/non-model nested state safely.
            report = HospitalIntelligenceReport.model_validate(
                report_source.model_dump(mode="python")
            )
        elif isinstance(report_source, Path):
            if not report_source.is_file():
                raise InvalidHospitalReportError(
                    f"Phase 3 report file not found: {report_source}"
                )
            raw_text = report_source.read_text(encoding="utf-8")
            report = HospitalIntelligenceReport.model_validate_json(raw_text)
        elif isinstance(report_source, str):
            candidate_path = Path(report_source)
            if candidate_path.exists() and candidate_path.is_file():
                report = HospitalIntelligenceReport.model_validate_json(
                    candidate_path.read_text(encoding="utf-8")
                )
            else:
                report = HospitalIntelligenceReport.model_validate_json(report_source)
        elif isinstance(report_source, Mapping):
            report = HospitalIntelligenceReport.model_validate(dict(report_source))
        else:
            raise InvalidHospitalReportError(
                f"Unsupported report_source type: {type(report_source).__name__}"
            )
    except InvalidHospitalReportError:
        raise
    except (ValidationError, ValueError, OSError, UnicodeDecodeError) as exc:
        raise InvalidHospitalReportError(
            f"Invalid Phase 3 HospitalIntelligenceReport structure: {exc}"
        ) from exc

    # Verify complete 50-hospital coverage and uniqueness.
    hospital_ids = [rec.profile.hospital_id for rec in report.hospitals]
    if len(hospital_ids) != len(set(hospital_ids)):
        raise InvalidHospitalReportError("Phase 3 report contains duplicate hospital_id entries.")
    if set(hospital_ids) != set(EXPECTED_HOSPITAL_IDS) or len(hospital_ids) != EXPECTED_HOSPITAL_COUNT:
        missing = sorted(set(EXPECTED_HOSPITAL_IDS) - set(hospital_ids))
        extra = sorted(set(hospital_ids) - set(EXPECTED_HOSPITAL_IDS))
        raise InvalidHospitalReportError(
            f"Phase 3 report hospital_id set mismatch. Missing={missing[:5]}, Extra={extra[:5]}"
        )

    # Verify explicit synthetic/non-live provenance and summary consistency.
    if report.data_provenance.is_synthetic is not True or report.data_provenance.is_live_hospital_data is not False:
        raise InvalidHospitalReportError(
            "Phase 3 report provenance violates synthetic/non-live safety contract."
        )
    if report.summary.total_hospitals != len(report.hospitals):
        raise InvalidHospitalReportError(
            f"Phase 3 report summary.total_hospitals ({report.summary.total_hospitals}) "
            f"does not match len(hospitals) ({len(report.hospitals)})."
        )

    # Verify forecast vs. observed separation flags on every record.
    for rec in report.hospitals:
        if rec.observed_dispatchable_resources.is_forecast is not False:
            raise InvalidHospitalReportError(
                f"Hospital {rec.profile.hospital_id} observed resources falsely labeled is_forecast=True."
            )
        if rec.observed_dispatchable_resources.is_confirmed_live_availability is not False:
            raise InvalidHospitalReportError(
                f"Hospital {rec.profile.hospital_id} synthetic resources falsely labeled confirmed live."
            )
        if rec.forecast_t_plus_3h.is_forecast is not True:
            raise InvalidHospitalReportError(
                f"Hospital {rec.profile.hospital_id} forecast missing is_forecast=True."
            )
        if rec.forecast_t_plus_3h.is_confirmed_availability is not False:
            raise InvalidHospitalReportError(
                f"Hospital {rec.profile.hospital_id} forecast falsely labeled confirmed availability."
            )

    return report


def validate_report_freshness(
    report: HospitalIntelligenceReport,
    reference_timestamp_utc: datetime,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
) -> DataFreshnessInfo:
    """Reject stale, future-dated, or naive-timestamp hospital intelligence reports."""
    if max_report_age_minutes < 0 or max_resource_staleness_minutes < 0:
        raise ValueError("Freshness tolerances must be >= 0 minutes.")
    if reference_timestamp_utc.tzinfo is None or reference_timestamp_utc.utcoffset() is None:
        raise InvalidHospitalReportError(
            "reference_timestamp_utc must be timezone-aware UTC."
        )

    ref_utc = reference_timestamp_utc.astimezone(timezone.utc)
    as_of_utc = report.as_of_timestamp_utc.astimezone(timezone.utc)
    generated_utc = report.generated_at_utc.astimezone(timezone.utc)

    report_age_minutes = (ref_utc - as_of_utc).total_seconds() / 60.0
    if report_age_minutes < 0:
        raise StaleHospitalReportError(
            f"Phase 3 report timestamp ({as_of_utc.isoformat()}) is in the future relative "
            f"to request timestamp ({ref_utc.isoformat()})."
        )
    if report_age_minutes > float(max_report_age_minutes):
        raise StaleHospitalReportError(
            f"Phase 3 report is stale: report as_of={as_of_utc.isoformat()}, "
            f"request={ref_utc.isoformat()}, age={report_age_minutes:.2f} min "
            f"(max allowed={max_report_age_minutes} min). Historical reports cannot be "
            "treated as current live availability."
        )

    max_hosp_age = 0.0
    stale_hospitals: List[Tuple[str, float]] = []
    for rec in report.hospitals:
        obs_ts = rec.observed_dispatchable_resources.resource_timestamp_utc.astimezone(timezone.utc)
        if obs_ts > ref_utc:
            raise StaleHospitalReportError(
                f"Hospital {rec.profile.hospital_id} resource timestamp ({obs_ts.isoformat()}) "
                f"is after request timestamp ({ref_utc.isoformat()})."
            )
        obs_age = max(
            rec.observed_dispatchable_resources.resource_age_minutes,
            (ref_utc - obs_ts).total_seconds() / 60.0,
        )
        max_hosp_age = max(max_hosp_age, obs_age)
        if obs_age > float(max_resource_staleness_minutes):
            stale_hospitals.append((rec.profile.hospital_id, round(obs_age, 2)))

    if stale_hospitals:
        raise StaleHospitalReportError(
            f"Stale hospital resource records detected for {len(stale_hospitals)} hospital(s) "
            f"(max allowed={max_resource_staleness_minutes} min). Sample={stale_hospitals[:5]}"
        )

    return DataFreshnessInfo(
        request_timestamp_utc=ref_utc,
        report_as_of_timestamp_utc=as_of_utc,
        report_generated_at_utc=generated_utc,
        report_age_minutes=round(report_age_minutes, 4),
        max_report_age_minutes=max_report_age_minutes,
        max_hospital_resource_age_minutes=round(max_hosp_age, 4),
        max_resource_staleness_minutes=max_resource_staleness_minutes,
    )


def _evaluate_record_against_constraints(
    record: HospitalIntelligenceRecord,
    constraints: Phase3Constraints,
) -> List[str]:
    """Defensive hard-constraint verification using strictly Phase 3 observed fields.

    Never inspects ``forecast_t_plus_3h`` so predictions can never override hard
    specialty, operating-status, or resource availability requirements.
    """
    reasons: List[str] = list(record.dispatch_assessment.exclusion_reasons)
    op_status = record.dispatch_assessment.operating_status
    if op_status == "Completely Unavailable" and "OPERATING_STATUS_COMPLETELY_UNAVAILABLE" not in reasons:
        reasons.append("OPERATING_STATUS_COMPLETELY_UNAVAILABLE")

    obs = record.observed_dispatchable_resources
    specs = record.profile.specialties

    # Specialty capability & staff checks using Phase 3's exact mappings.
    for spec in constraints.required_specialties:
        cap_col = SPECIALTY_CAPABILITY_COLUMN[spec]
        if not bool(getattr(specs, cap_col)):
            tag = f"MISSING_REQUIRED_SPECIALTY:{spec}"
            if tag not in reasons:
                reasons.append(tag)
        elif constraints.require_staff_on_duty_for_specialties:
            for res_col in SPECIALTY_STAFF_REQUIREMENTS[spec]:
                if getattr(obs, res_col) <= 0:
                    tag = f"NO_REQUIRED_SPECIALTY_RESOURCE:{spec}:{res_col}"
                    if tag not in reasons:
                        reasons.append(tag)

    if constraints.requires_ventilator and not bool(specs.offers_critical_care):
        tag = "MISSING_REQUIRED_SPECIALTY:critical_care_for_ventilator"
        if tag not in reasons:
            reasons.append(tag)

    min_checks = [
        ("available_general_beds", constraints.min_available_general_beds),
        ("available_icu_beds", max(constraints.min_available_icu_beds, 1 if constraints.requires_icu else 0)),
        ("available_emergency_beds", constraints.min_available_emergency_beds),
        ("available_ventilators", max(constraints.min_available_ventilators, 1 if constraints.requires_ventilator else 0)),
        ("emergency_doctors_on_duty", constraints.min_emergency_doctors),
        ("nurses_on_duty", constraints.min_nurses),
        ("emergency_teams_available", max(constraints.min_emergency_teams, 1 if constraints.requires_emergency_team else 0)),
    ]
    for field_name, required_min in min_checks:
        if required_min > 0 and getattr(obs, field_name) < required_min:
            tag = f"INSUFFICIENT_RESOURCE:{field_name}:{getattr(obs, field_name)}<{required_min}"
            if tag not in reasons:
                reasons.append(tag)

    return reasons


def consume_phase3_report(
    report_source: ReportSource,
    request: PatientDispatchRequest,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    require_constraints_match: bool = True,
) -> Phase3HospitalSnapshot:
    """Validate and extract hospital eligibility/resources from a Phase 3 report.

    Args:
        report_source: ``HospitalIntelligenceReport``, dict, JSON string, or file path.
        request: Validated ``PatientDispatchRequest``.
        max_report_age_minutes: Max allowed gap between ``request_timestamp_utc`` and
            ``report.as_of_timestamp_utc``. Defaults to ``0`` (exact match required).
        max_resource_staleness_minutes: Max allowed per-hospital resource age.
        require_constraints_match: When ``True`` (default), reject reports whose
            ``request_constraints_applied`` do not exactly match the converted request.
            When ``False``, unfiltered reports are defensively re-checked against
            every hard specialty/resource/status constraint using observed fields only.
    """
    constraints = convert_request_to_phase3_constraints(request)
    report = load_and_validate_phase3_report(report_source)
    freshness = validate_report_freshness(
        report=report,
        reference_timestamp_utc=request.request_timestamp_utc,
        max_report_age_minutes=max_report_age_minutes,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
    )

    constraints_matched = report.request_constraints_applied == constraints
    if require_constraints_match and not constraints_matched:
        raise InvalidHospitalReportError(
            "Phase 3 report request_constraints_applied does not match the converted "
            "PatientDispatchRequest constraints. Regenerate the snapshot via "
            "fetch_hospital_intelligence_for_request() or pass require_constraints_match=False."
        )

    eligible: List[ExtractedHospitalEntry] = []
    restricted: List[ExtractedHospitalEntry] = []
    unavailable: List[ExtractedHospitalEntry] = []
    excluded: List[ExtractedHospitalEntry] = []

    for rec in report.hospitals:
        hid = rec.profile.hospital_id
        op_status = rec.dispatch_assessment.operating_status
        is_unavailable = op_status == "Completely Unavailable"
        is_restricted = op_status == "Temporarily Limited"

        # Guardrail: Temporarily Limited hospitals must never exceed 50% dispatch factor.
        if is_restricted and rec.dispatch_assessment.dispatch_capacity_factor > 0.50:
            raise InvalidHospitalReportError(
                f"Temporarily Limited hospital {hid} violates 50% dispatch capacity cap "
                f"(factor={rec.dispatch_assessment.dispatch_capacity_factor})."
            )

        if constraints_matched:
            reasons = list(rec.dispatch_assessment.exclusion_reasons)
            is_eligible = bool(rec.dispatch_assessment.dispatch_eligible) and not is_unavailable
        else:
            reasons = _evaluate_record_against_constraints(rec, constraints)
            is_eligible = (len(reasons) == 0) and not is_unavailable

        entry = ExtractedHospitalEntry(
            hospital_id=hid,
            profile=rec.profile,
            dispatch_assessment=rec.dispatch_assessment,
            observed_dispatchable_resources=rec.observed_dispatchable_resources,
            forecast_t_plus_3h=rec.forecast_t_plus_3h,
            is_eligible_for_request=is_eligible,
            is_restricted=is_restricted,
            is_unavailable=is_unavailable,
            bridge_exclusion_reasons=reasons,
        )

        if is_unavailable:
            unavailable.append(entry)
        if is_eligible:
            eligible.append(entry)
            if is_restricted:
                restricted.append(entry)
        else:
            excluded.append(entry)

    # Final safety invariant: no unavailable hospital can ever appear in eligible list.
    elig_ids = [e.hospital_id for e in eligible]
    unavail_ids = [e.hospital_id for e in unavailable]
    if set(elig_ids) & set(unavail_ids):
        raise InvalidHospitalReportError(
            "Safety invariant violated: Completely Unavailable hospital found in eligible list."
        )

    return Phase3HospitalSnapshot(
        patient_id=request.patient_id,
        emergency_id=request.emergency_id,
        request_timestamp_utc=request.request_timestamp_utc,
        constraints_passed=constraints,
        freshness=freshness,
        provenance=report.data_provenance,
        constraints_matched_in_report=constraints_matched,
        model_caveats=list(report.model_caveats),
        safety_notices=list(report.safety_notices),
        total_hospitals=len(report.hospitals),
        eligible_hospital_ids=elig_ids,
        restricted_hospital_ids=[e.hospital_id for e in restricted],
        unavailable_hospital_ids=unavail_ids,
        excluded_hospital_ids=[e.hospital_id for e in excluded],
        eligible_hospitals=eligible,
        restricted_hospitals=restricted,
        unavailable_hospitals=unavailable,
        excluded_hospitals=excluded,
    )


def fetch_hospital_intelligence_for_request(
    request: PatientDispatchRequest,
    agent: Optional[HospitalIntelligenceAgent] = None,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
) -> Phase3HospitalSnapshot:
    """Pass patient constraints directly to Phase 3's agent and return a validated snapshot.

    Does NOT rank hospitals, compute distances, run OR-Tools, or allocate/dispatch.
    """
    constraints = convert_request_to_phase3_constraints(request)
    phase3_agent = agent if agent is not None else HospitalIntelligenceAgent()
    try:
        report = phase3_agent.generate_snapshot(
            as_of_timestamp_utc=request.request_timestamp_utc,
            constraints=constraints,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
    except Exception as exc:
        raise Phase3IntegrationError(
            f"Phase 3 HospitalIntelligenceAgent failed for timestamp "
            f"{request.request_timestamp_utc.isoformat()}: {exc}"
        ) from exc

    return consume_phase3_report(
        report_source=report,
        request=request,
        max_report_age_minutes=max_report_age_minutes,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
        require_constraints_match=True,
    )
