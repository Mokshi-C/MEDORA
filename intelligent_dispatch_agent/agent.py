"""Phase 4 Step 4.6: End-to-End Intelligent Dispatch Recommendation Agent.

Orchestrates Steps 4.1–4.5 into a single auditable, human-in-the-loop
decision-support workflow:

    PatientDispatchRequest
      -> Validate patient request
      -> Duplicate emergency check
      -> Fetch / validate Phase 3 Hospital Intelligence
      -> Validate freshness
      -> Medical Compatibility Engine (hard gate)
      -> Geographic Distance Calculation Engine (Haversine straight-line)
      -> Hospital Ranking Engine (explainable normalized weights)
      -> DispatchRecommendationReport (requires human approval)

Strict safety guarantees:
- NEVER automatically allocates a patient, reserves beds, or dispatches an ambulance.
- ALWAYS sets ``automatic_dispatch_performed=False`` and ``requires_human_approval=True``.
- NEVER forces a hospital recommendation when zero hospitals qualify; returns
  ``NO_SUITABLE_HOSPITAL`` with an explicit human-escalation recommendation.
- NEVER treats synthetic data or ML occupancy forecasts as live confirmed availability.
- Preserves the full audit trail (compatibility, distance, ranking, rejections, warnings).
- No OR-Tools optimization and no LangGraph dependency in Step 4.6.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional, Set, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.schemas import DataProvenance

from .compatibility import (
    CompatibilityError,
    MedicalCompatibilityReport,
    StaleCompatibilityDataError,
    evaluate_medical_compatibility,
)
from .distance import (
    DistanceCalculationError,
    DistanceCalculator,
    HospitalDistanceReport,
    InvalidCoordinateError,
    calculate_hospital_distances,
)
from .phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DataFreshnessInfo,
    InvalidHospitalReportError,
    Phase3HospitalSnapshot,
    Phase3IntegrationError,
    ReportSource,
    StaleHospitalReportError,
    consume_phase3_report,
    fetch_hospital_intelligence_for_request,
)
from .ranking import (
    DEFAULT_DISTANCE_SCALE_KM,
    DEFAULT_TRAVEL_TIME_SCALE_MINUTES,
    HospitalRankingReport,
    RankedHospitalEntry,
    RankingError,
    RankingWeights,
    StaleRankingDataError,
    rank_compatible_hospitals,
)
from .schemas import PatientDispatchRequest

SCHEMA_VERSION = "1.0.0"

DispatchRecommendationStatus = Literal[
    "RECOMMENDED",
    "RECOMMENDED_RESTRICTED",
    "NO_SUITABLE_HOSPITAL",
    "DATA_STALE_ESCALATED",
    "DUPLICATE_REQUEST_REJECTED",
    "INVALID_COORDINATES_ESCALATED",
    "RANKING_FAILED_ESCALATED",
    "INVALID_REQUEST",
]

_ESCALATION_STATUSES = frozenset({
    "NO_SUITABLE_HOSPITAL",
    "DATA_STALE_ESCALATED",
    "DUPLICATE_REQUEST_REJECTED",
    "INVALID_COORDINATES_ESCALATED",
    "RANKING_FAILED_ESCALATED",
    "INVALID_REQUEST",
})


class DispatchAgentError(ValueError):
    """Base exception for strict-mode IntelligentDispatchAgent errors."""


class DuplicateEmergencyRequestError(DispatchAgentError):
    """Raised in strict mode when an emergency_id has already been processed."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RejectedHospitalAudit(_StrictModel):
    """Audit record for a hospital rejected from recommendation."""

    hospital_id: str
    operating_status: str
    rejection_reasons: List[str] = Field(default_factory=list)


class DispatchAuditTrail(_StrictModel):
    """Full immutable audit trail from Phases 3 and 4 Steps 4.2–4.5."""

    provenance: DataProvenance
    freshness: DataFreshnessInfo
    model_caveats: List[str] = Field(default_factory=list)
    safety_notices: List[str] = Field(default_factory=list)
    compatibility_report: Optional[MedicalCompatibilityReport] = None
    distance_report: Optional[HospitalDistanceReport] = None
    ranking_report: Optional[HospitalRankingReport] = None


class DispatchRecommendationReport(_StrictModel):
    """Human-in-the-loop dispatch recommendation output (decision support ONLY)."""

    schema_version: str = SCHEMA_VERSION
    emergency_id: str
    patient_id: str
    dispatch_status: DispatchRecommendationStatus
    recommended_hospital: Optional[RankedHospitalEntry] = None
    alternative_hospitals: List[RankedHospitalEntry] = Field(default_factory=list)
    ranked_hospitals: List[RankedHospitalEntry] = Field(default_factory=list)
    rejected_hospitals: List[RejectedHospitalAudit] = Field(default_factory=list)
    rejection_reasons: Dict[str, List[str]] = Field(default_factory=dict)
    recommendation_explanation: str
    escalation_required: bool
    escalation_recommendation: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    generated_timestamp_utc: datetime
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    forecast_used_for_availability: Literal[False] = False
    audit_trail: Optional[DispatchAuditTrail] = None

    @model_validator(mode="after")
    def _enforce_safety_invariants(self) -> "DispatchRecommendationReport":
        if self.dispatch_status in _ESCALATION_STATUSES:
            if self.recommended_hospital is not None:
                raise ValueError(
                    f"dispatch_status='{self.dispatch_status}' must never include a recommended_hospital."
                )
            if not self.escalation_required:
                raise ValueError(
                    f"dispatch_status='{self.dispatch_status}' must set escalation_required=True."
                )
        else:
            if self.recommended_hospital is None:
                raise ValueError(
                    f"dispatch_status='{self.dispatch_status}' requires a recommended_hospital."
                )
            if self.recommended_hospital.compatibility_status == "INELIGIBLE":  # type: ignore[comparison-overlap]
                raise ValueError("Recommended hospital cannot be INELIGIBLE.")
        return self


_BASE_WARNINGS: List[str] = [
    "SYNTHETIC_DEMONSTRATION_DATA_ONLY: All hospital profiles, resources, coordinates, and forecasts are simulated — NOT live hospital availability.",
    "HUMAN_APPROVAL_REQUIRED: This system generates recommendations only. It never allocates patients, reserves beds, or dispatches ambulances.",
    "NO_FORECAST_AS_AVAILABILITY: Predicted occupancy/demand (forecast_t_plus_3h) is NOT confirmed bed capacity.",
]


def _build_rejected_audit(
    compatibility_report: Optional[MedicalCompatibilityReport],
    ranking_report: Optional[HospitalRankingReport],
) -> tuple[List[RejectedHospitalAudit], Dict[str, List[str]]]:
    reasons_by_id: Dict[str, List[str]] = {}
    status_by_id: Dict[str, str] = {}

    if compatibility_report is not None:
        for res in compatibility_report.results:
            status_by_id[res.hospital_id] = res.operating_status
            if not res.is_medically_compatible:
                reasons_by_id[res.hospital_id] = list(res.rejection_reasons or ["MEDICALLY_INELIGIBLE"])

    if ranking_report is not None:
        for excl in ranking_report.excluded_from_ranking:
            existing = reasons_by_id.setdefault(excl.hospital_id, [])
            for reason in excl.reasons:
                if reason not in existing:
                    existing.append(reason)
            status_by_id.setdefault(excl.hospital_id, "UNKNOWN")

    rejected_list = [
        RejectedHospitalAudit(
            hospital_id=hid,
            operating_status=status_by_id.get(hid, "UNKNOWN"),
            rejection_reasons=reasons_by_id[hid],
        )
        for hid in sorted(reasons_by_id.keys())
    ]
    return rejected_list, {r.hospital_id: r.rejection_reasons for r in rejected_list}


class IntelligentDispatchAgent:
    """Orchestrates MediFlow Phase 4 decision-support recommendation pipeline."""

    def __init__(
        self,
        phase3_agent: Optional[HospitalIntelligenceAgent] = None,
        max_alternatives: int = 3,
        default_max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
        default_max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
        ranking_weights: Optional[RankingWeights] = None,
        distance_scale_km: float = DEFAULT_DISTANCE_SCALE_KM,
        travel_time_scale_minutes: float = DEFAULT_TRAVEL_TIME_SCALE_MINUTES,
        distance_calculator: Optional[DistanceCalculator] = None,
    ) -> None:
        if max_alternatives < 0:
            raise ValueError("max_alternatives must be >= 0.")
        self._phase3_agent = phase3_agent
        self.max_alternatives = max_alternatives
        self.default_max_report_age_minutes = default_max_report_age_minutes
        self.default_max_resource_staleness_minutes = default_max_resource_staleness_minutes
        self.ranking_weights = ranking_weights
        self.distance_scale_km = distance_scale_km
        self.travel_time_scale_minutes = travel_time_scale_minutes
        self.distance_calculator = distance_calculator
        self._processed_emergency_ids: Set[str] = set()

    @property
    def processed_emergency_ids(self) -> Set[str]:
        return set(self._processed_emergency_ids)

    def _get_phase3_agent(self) -> HospitalIntelligenceAgent:
        if self._phase3_agent is None:
            self._phase3_agent = HospitalIntelligenceAgent()
        return self._phase3_agent

    def _escalation_report(
        self,
        emergency_id: str,
        patient_id: str,
        dispatch_status: DispatchRecommendationStatus,
        explanation: str,
        escalation_recommendation: str,
        extra_warnings: Optional[List[str]] = None,
        rejected_hospitals: Optional[List[RejectedHospitalAudit]] = None,
        rejection_reasons: Optional[Dict[str, List[str]]] = None,
        audit_trail: Optional[DispatchAuditTrail] = None,
    ) -> DispatchRecommendationReport:
        warnings = list(_BASE_WARNINGS)
        if extra_warnings:
            warnings.extend(extra_warnings)
        return DispatchRecommendationReport(
            emergency_id=emergency_id,
            patient_id=patient_id,
            dispatch_status=dispatch_status,
            recommended_hospital=None,
            alternative_hospitals=[],
            ranked_hospitals=[],
            rejected_hospitals=rejected_hospitals or [],
            rejection_reasons=rejection_reasons or {},
            recommendation_explanation=explanation,
            escalation_required=True,
            escalation_recommendation=escalation_recommendation,
            warnings=list(dict.fromkeys(warnings)),
            generated_timestamp_utc=datetime.now(timezone.utc),
            audit_trail=audit_trail,
        )

    def recommend_dispatch(
        self,
        request_input: Union[PatientDispatchRequest, Mapping[str, Any]],
        report_source: Optional[ReportSource] = None,
        require_constraints_match: bool = False,
        max_report_age_minutes: Optional[int] = None,
        max_resource_staleness_minutes: Optional[int] = None,
        travel_time_minutes_by_hospital: Optional[Mapping[str, float]] = None,
        travel_time_verified_road_network: bool = False,
        allow_duplicate: bool = False,
        raise_on_error: bool = False,
    ) -> DispatchRecommendationReport:
        """Execute the full Phase 4 recommendation workflow safely."""
        eff_report_age = (
            self.default_max_report_age_minutes
            if max_report_age_minutes is None
            else max_report_age_minutes
        )
        eff_res_age = (
            self.default_max_resource_staleness_minutes
            if max_resource_staleness_minutes is None
            else max_resource_staleness_minutes
        )

        # Step 1: Validate patient request
        try:
            if isinstance(request_input, PatientDispatchRequest):
                request = PatientDispatchRequest.model_validate(
                    request_input.model_dump(mode="python")
                )
            elif isinstance(request_input, Mapping):
                request = PatientDispatchRequest.model_validate(dict(request_input))
            else:
                raise TypeError(
                    f"Expected PatientDispatchRequest or Mapping, got {type(request_input).__name__}."
                )
        except (ValidationError, TypeError, ValueError) as exc:
            if raise_on_error:
                raise DispatchAgentError(f"Invalid patient request: {exc}") from exc
            raw_eid = str(request_input.get("emergency_id", "UNKNOWN")) if isinstance(request_input, Mapping) else "UNKNOWN"
            raw_pid = str(request_input.get("patient_id", "UNKNOWN")) if isinstance(request_input, Mapping) else "UNKNOWN"
            return self._escalation_report(
                emergency_id=raw_eid,
                patient_id=raw_pid,
                dispatch_status="INVALID_REQUEST",
                explanation=f"Patient dispatch request failed validation: {exc}",
                escalation_recommendation=(
                    "Return request to clinician/dispatch operator to correct missing, "
                    "invalid, or unconfirmed fields before hospital matching."
                ),
                extra_warnings=["INVALID_PATIENT_REQUEST: No hospital matching was performed."],
            )

        # Step 2: Duplicate emergency request check
        if not allow_duplicate and request.emergency_id in self._processed_emergency_ids:
            msg = (
                f"Duplicate emergency request detected for emergency_id='{request.emergency_id}'. "
                "Skipping duplicate recommendation to prevent accidental double allocation."
            )
            if raise_on_error:
                raise DuplicateEmergencyRequestError(msg)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="DUPLICATE_REQUEST_REJECTED",
                explanation=msg,
                escalation_recommendation=(
                    "Verify with human dispatch coordinator whether this emergency already has "
                    "an active recommendation before issuing a new evaluation."
                ),
                extra_warnings=["DUPLICATE_EMERGENCY_REQUEST"],
            )

        # Step 3: Fetch / consume Phase 3 Hospital Intelligence & validate freshness
        snapshot: Optional[Phase3HospitalSnapshot] = None
        try:
            if report_source is not None:
                snapshot = consume_phase3_report(
                    report_source=report_source,
                    request=request,
                    max_report_age_minutes=eff_report_age,
                    max_resource_staleness_minutes=eff_res_age,
                    require_constraints_match=require_constraints_match,
                )
            else:
                snapshot = fetch_hospital_intelligence_for_request(
                    request=request,
                    agent=self._get_phase3_agent(),
                    max_resource_staleness_minutes=eff_res_age,
                    max_report_age_minutes=eff_report_age,
                )
        except (StaleHospitalReportError, InvalidHospitalReportError, Phase3IntegrationError) as exc:
            if raise_on_error:
                raise
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="DATA_STALE_ESCALATED",
                explanation=f"Hospital intelligence retrieval or freshness validation failed: {exc}",
                escalation_recommendation=(
                    "Refresh live hospital resource status feeds and escalate immediately "
                    "to the regional dispatch supervisor; do not rely on stale or missing data."
                ),
                extra_warnings=["PHASE3_DATA_STALE_OR_UNAVAILABLE"],
            )

        # Step 4: Medical Compatibility Engine (hard gate)
        try:
            comp_report = evaluate_medical_compatibility(
                request=request,
                snapshot=snapshot,
                max_report_age_minutes=eff_report_age,
                max_resource_staleness_minutes=eff_res_age,
                evaluate_all_snapshot_hospitals=True,
            )
        except StaleCompatibilityDataError as exc:
            if raise_on_error:
                raise
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="DATA_STALE_ESCALATED",
                explanation=f"Medical compatibility rejected stale hospital data: {exc}",
                escalation_recommendation=(
                    "Obtain current hospital resource confirmation and escalate to human dispatch supervisor."
                ),
                extra_warnings=["STALE_DATA_REJECTED_BY_COMPATIBILITY_ENGINE"],
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                ),
            )
        except CompatibilityError as exc:
            if raise_on_error:
                raise
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="DATA_STALE_ESCALATED",
                explanation=f"Medical compatibility validation failed: {exc}",
                escalation_recommendation="Escalate to human dispatch supervisor to inspect data integrity.",
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                ),
            )

        if comp_report.compatible_count == 0:
            rejected, rej_map = _build_rejected_audit(comp_report, None)
            self._processed_emergency_ids.add(request.emergency_id)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="NO_SUITABLE_HOSPITAL",
                explanation=(
                    f"Zero of {comp_report.total_evaluated} hospitals satisfied all mandatory "
                    "medical, specialty, operating-status, and resource requirements. "
                    "No hospital was forced or substituted."
                ),
                escalation_recommendation=(
                    "ESCALATE IMMEDIATELY to medical control / regional EMS command to consider "
                    "expanded catchment hospitals, inter-facility stabilization, or mutual-aid protocols."
                ),
                extra_warnings=list(comp_report.synthetic_data_warnings),
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                    compatibility_report=comp_report,
                ),
            )

        # Step 5: Geographic Distance Calculation Engine
        try:
            dist_report = calculate_hospital_distances(
                request=request,
                compatibility_report=comp_report,
                hospital_locations=snapshot,
                calculator=self.distance_calculator,
            )
        except (InvalidCoordinateError, DistanceCalculationError) as exc:
            if raise_on_error:
                raise
            rejected, rej_map = _build_rejected_audit(comp_report, None)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="INVALID_COORDINATES_ESCALATED",
                explanation=f"Geographic distance calculation failed due to invalid/missing coordinates: {exc}",
                escalation_recommendation=(
                    "Verify patient and hospital latitude/longitude coordinates manually and "
                    "escalate to the human dispatch coordinator."
                ),
                extra_warnings=["INVALID_OR_MISSING_COORDINATES"],
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                    compatibility_report=comp_report,
                ),
            )

        if dist_report.candidate_count == 0:
            rejected, rej_map = _build_rejected_audit(comp_report, None)
            self._processed_emergency_ids.add(request.emergency_id)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="NO_SUITABLE_HOSPITAL",
                explanation="No compatible hospitals produced valid candidate distances.",
                escalation_recommendation=(
                    "ESCALATE IMMEDIATELY to EMS command to review compatible hospitals and coordinates manually."
                ),
                extra_warnings=list(dist_report.distance_warnings),
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                    compatibility_report=comp_report,
                    distance_report=dist_report,
                ),
            )

        # Step 6: Hospital Ranking Engine
        try:
            rank_report = rank_compatible_hospitals(
                request=request,
                compatibility_report=comp_report,
                distance_report=dist_report,
                snapshot=snapshot,
                weights=self.ranking_weights,
                distance_scale_km=self.distance_scale_km,
                travel_time_minutes_by_hospital=travel_time_minutes_by_hospital,
                travel_time_verified_road_network=travel_time_verified_road_network,
                travel_time_scale_minutes=self.travel_time_scale_minutes,
                max_report_age_minutes=eff_report_age,
                max_resource_staleness_minutes=eff_res_age,
            )
        except StaleRankingDataError as exc:
            if raise_on_error:
                raise
            rejected, rej_map = _build_rejected_audit(comp_report, None)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="DATA_STALE_ESCALATED",
                explanation=f"Ranking rejected stale hospital data: {exc}",
                escalation_recommendation="Refresh hospital resource data and escalate to human dispatch supervisor.",
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                    compatibility_report=comp_report,
                    distance_report=dist_report,
                ),
            )
        except (RankingError, Exception) as exc:
            if raise_on_error:
                raise
            rejected, rej_map = _build_rejected_audit(comp_report, None)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="RANKING_FAILED_ESCALATED",
                explanation=f"Hospital ranking failed unexpectedly: {type(exc).__name__}: {exc}",
                escalation_recommendation=(
                    "Escalate compatible candidate list from audit_trail.compatibility_report "
                    "directly to human dispatch supervisor for manual selection."
                ),
                extra_warnings=["RANKING_ENGINE_FAILURE"],
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=DispatchAuditTrail(
                    provenance=snapshot.provenance,
                    freshness=snapshot.freshness,
                    model_caveats=list(snapshot.model_caveats),
                    safety_notices=list(snapshot.safety_notices),
                    compatibility_report=comp_report,
                    distance_report=dist_report,
                ),
            )

        rejected, rej_map = _build_rejected_audit(comp_report, rank_report)
        audit_trail = DispatchAuditTrail(
            provenance=snapshot.provenance,
            freshness=snapshot.freshness,
            model_caveats=list(snapshot.model_caveats),
            safety_notices=list(snapshot.safety_notices),
            compatibility_report=comp_report,
            distance_report=dist_report,
            ranking_report=rank_report,
        )

        if rank_report.ranking_status == "NO_SUITABLE_HOSPITALS" or not rank_report.ranked_hospitals:
            self._processed_emergency_ids.add(request.emergency_id)
            return self._escalation_report(
                emergency_id=request.emergency_id,
                patient_id=request.patient_id,
                dispatch_status="NO_SUITABLE_HOSPITAL",
                explanation=(
                    "Zero hospitals remained eligible after hard compatibility, distance, "
                    "freshness, and ranking eligibility gates."
                ),
                escalation_recommendation=(
                    "ESCALATE IMMEDIATELY to medical control / regional EMS command."
                ),
                extra_warnings=list(rank_report.warnings),
                rejected_hospitals=rejected,
                rejection_reasons=rej_map,
                audit_trail=audit_trail,
            )

        # Step 7: Build human-in-the-loop recommendation report
        recommended = rank_report.ranked_hospitals[0]
        alternatives = rank_report.ranked_hospitals[1 : 1 + self.max_alternatives]
        is_top_restricted = recommended.compatibility_status == "COMPATIBLE_RESTRICTED"
        dispatch_status: DispatchRecommendationStatus = (
            "RECOMMENDED_RESTRICTED" if is_top_restricted else "RECOMMENDED"
        )

        warnings: List[str] = list(_BASE_WARNINGS)
        warnings.extend(comp_report.synthetic_data_warnings)
        warnings.extend(dist_report.distance_warnings)
        warnings.extend(rank_report.warnings)
        warnings.extend(recommended.warnings)

        escalation_required = is_top_restricted
        escalation_rec = (
            "Top recommendation is operating under Temporarily Limited 50% dispatch restriction; "
            "human dispatch supervisor confirmation required before any transfer."
            if is_top_restricted
            else None
        )

        explanation = (
            f"Recommended {recommended.hospital_id} (rank 1 of {rank_report.ranked_count} eligible hospitals; "
            f"{len(rejected)} rejected) for clinician-confirmed {request.clinician_confirmed_severity.value} "
            f"{request.emergency_category.value} emergency requiring "
            f"{', '.join(s.value for s in request.all_required_specialties)} ({request.required_bed_type.value} bed). "
            f"{recommended.ranking_explanation} "
            f"Human approval is required before any allocation, bed reservation, or ambulance dispatch."
        )

        self._processed_emergency_ids.add(request.emergency_id)
        return DispatchRecommendationReport(
            emergency_id=request.emergency_id,
            patient_id=request.patient_id,
            dispatch_status=dispatch_status,
            recommended_hospital=recommended,
            alternative_hospitals=alternatives,
            ranked_hospitals=rank_report.ranked_hospitals,
            rejected_hospitals=rejected,
            rejection_reasons=rej_map,
            recommendation_explanation=explanation,
            escalation_required=escalation_required,
            escalation_recommendation=escalation_rec,
            warnings=list(dict.fromkeys(warnings)),
            generated_timestamp_utc=datetime.now(timezone.utc),
            audit_trail=audit_trail,
        )
