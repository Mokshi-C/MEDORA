"""Phase 4 Step 4.5: Explainable Intelligent Hospital Ranking Engine.

Ranks strictly medically compatible hospitals using transparent, normalized
weighted factors OUTSIDE the hard medical-compatibility gate.

Safety & design guarantees:
- Hard eligibility gate: ONLY ``COMPATIBLE`` and ``COMPATIBLE_RESTRICTED``
  hospitals may enter ``ranked_hospitals``. ``INELIGIBLE`` and
  ``Completely Unavailable`` hospitals are forbidden at both runtime and
  Pydantic schema level.
- Missing or stale hospital resource information disqualifies a hospital (or
  rejects a stale snapshot outright).
- Documented, normalized weights summing to 1.0:
    * ``distance_weight = 0.45`` (straight-line Haversine OR verified road travel time)
    * ``resource_weight = 0.35`` (observed dispatchable resource headroom only)
    * ``operational_status_weight = 0.20`` (Operational=1.0, Temporarily Limited=0.5)
- Restricted (``Temporarily Limited``) hospitals carry explicit warnings and
  receive a lower operational-status score (0.5 vs. 1.0) so they cannot outrank
  an unrestricted hospital with equivalent clinical/resource suitability and distance.
- Never claims straight-line Haversine distance is ambulance travel time.
- Never uses ``forecast_t_plus_3h`` (predicted occupancy) for ranking or availability.
- NO OR-Tools optimization and NO automatic patient dispatch/allocation.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Dict, List, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hospital_intelligence_agent.config import SPECIALTY_STAFF_REQUIREMENTS

from .compatibility import MedicalCompatibilityReport
from .distance import HospitalDistanceReport
from .phase3_bridge import ExtractedHospitalEntry, Phase3HospitalSnapshot
from .schemas import BedType, PatientDispatchRequest

DEFAULT_DISTANCE_SCALE_KM = 50.0
DEFAULT_TRAVEL_TIME_SCALE_MINUTES = 30.0
OPERATIONAL_STATUS_SCORES: Dict[str, float] = {
    "Operational": 1.0,
    "Temporarily Limited": 0.5,
}


class RankingError(ValueError):
    """Base error for hospital ranking failures."""


class RankingInputMismatchError(RankingError):
    """Raised when request, compatibility, distance, and snapshot inputs disagree."""


class StaleRankingDataError(RankingError):
    """Raised when the underlying Phase 3 snapshot is stale or future-dated."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RankingWeights(_StrictModel):
    """Explicit, documented scoring weights (strictly non-negative, sum to 1.0)."""

    distance_weight: float = Field(default=0.45, ge=0.0, le=1.0)
    resource_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    operational_status_weight: float = Field(default=0.20, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _must_sum_to_one(self) -> "RankingWeights":
        total = self.distance_weight + self.resource_weight + self.operational_status_weight
        if not math.isclose(total, 1.0, rel_tol=1e-6, abs_tol=1e-6):
            raise ValueError(
                f"RankingWeights must sum to 1.0, got {total:.6f}."
            )
        return self


class ExcludedFromRankingEntry(_StrictModel):
    """Audit record for a hospital excluded from the ranked candidate list."""

    hospital_id: str
    reasons: List[str]


class RankedHospitalEntry(_StrictModel):
    """Explainable ranked hospital candidate (restricted to eligible hospitals only)."""

    hospital_id: str
    rank: int = Field(ge=1)
    total_score: float = Field(ge=0.0, le=1.0)
    resource_score: float = Field(ge=0.0, le=1.0)
    distance_score: float = Field(ge=0.0, le=1.0)
    operational_status_score: float = Field(ge=0.0, le=1.0)
    compatibility_status: Literal["COMPATIBLE", "COMPATIBLE_RESTRICTED"]
    operating_status: Literal["Operational", "Temporarily Limited"]
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    distance_km: float = Field(ge=0.0)
    travel_time_minutes: Optional[float] = Field(default=None, ge=0.0)
    travel_time_used: bool = False
    is_straight_line_distance: bool = True
    score_components: Dict[str, float]
    ranking_explanation: str
    warnings: List[str] = Field(default_factory=list)
    is_synthetic_data: Literal[True] = True
    is_confirmed_live_availability: Literal[False] = False
    forecast_used_for_ranking: Literal[False] = False


class HospitalRankingReport(_StrictModel):
    """Structured output of Phase 4 Step 4.5 (ranking only — no dispatch allocation)."""

    patient_id: str
    emergency_id: str
    request_timestamp_utc: datetime
    report_as_of_timestamp_utc: datetime
    ranking_status: Literal["RANKED", "NO_SUITABLE_HOSPITALS"]
    weights_used: RankingWeights
    distance_scale_km: float
    travel_time_scale_minutes: float
    travel_time_used: bool
    is_straight_line_distance: bool
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False
    forecast_used_for_ranking: Literal[False] = False
    medical_compatibility_as_hard_gate: Literal[True] = True
    automatic_dispatch_performed: Literal[False] = False
    tie_breaker_policy: str = (
        "total_score DESC, Operational before Temporarily Limited, distance/travel_time ASC, "
        "resource_score DESC, hospital_id ASC"
    )
    total_evaluated: int = Field(ge=0)
    ranked_count: int = Field(ge=0)
    restricted_ranked_count: int = Field(ge=0)
    excluded_count: int = Field(ge=0)
    ranked_hospital_ids: List[str]
    ranked_hospitals: List[RankedHospitalEntry]
    excluded_from_ranking: List[ExcludedFromRankingEntry]
    warnings: List[str]


def _validate_inputs(
    request: PatientDispatchRequest,
    compatibility_report: MedicalCompatibilityReport,
    distance_report: HospitalDistanceReport,
    snapshot: Phase3HospitalSnapshot,
    max_report_age_minutes: Optional[int],
    max_resource_staleness_minutes: Optional[int],
) -> tuple[int, int]:
    if not isinstance(request, PatientDispatchRequest):
        raise TypeError(f"Expected PatientDispatchRequest, got {type(request).__name__}.")
    if not isinstance(compatibility_report, MedicalCompatibilityReport):
        raise TypeError(f"Expected MedicalCompatibilityReport, got {type(compatibility_report).__name__}.")
    if not isinstance(distance_report, HospitalDistanceReport):
        raise TypeError(f"Expected HospitalDistanceReport, got {type(distance_report).__name__}.")
    if not isinstance(snapshot, Phase3HospitalSnapshot):
        raise TypeError(f"Expected Phase3HospitalSnapshot, got {type(snapshot).__name__}.")

    for label, obj in [
        ("compatibility_report", compatibility_report),
        ("distance_report", distance_report),
        ("snapshot", snapshot),
    ]:
        if obj.patient_id != request.patient_id or obj.emergency_id != request.emergency_id:
            raise RankingInputMismatchError(
                f"{label} identity ({obj.patient_id}/{obj.emergency_id}) does not match "
                f"request ({request.patient_id}/{request.emergency_id})."
            )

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

    req_ts = request.request_timestamp_utc.astimezone(timezone.utc)
    as_of_ts = snapshot.freshness.report_as_of_timestamp_utc.astimezone(timezone.utc)
    age_min = (req_ts - as_of_ts).total_seconds() / 60.0
    if age_min < 0 or age_min > float(allowed_report_age):
        raise StaleRankingDataError(
            f"Phase 3 snapshot is stale or future-dated (age={age_min:.2f} min, "
            f"max allowed={allowed_report_age} min). Ranking rejected."
        )
    if snapshot.freshness.max_hospital_resource_age_minutes > float(allowed_res_age):
        raise StaleRankingDataError(
            f"Phase 3 snapshot contains stale resource records "
            f"(max age={snapshot.freshness.max_hospital_resource_age_minutes:.2f} min, "
            f"max allowed={allowed_res_age} min). Ranking rejected."
        )
    return allowed_report_age, allowed_res_age


def _compute_resource_score(
    request: PatientDispatchRequest,
    entry: ExtractedHospitalEntry,
) -> tuple[float, Dict[str, float]]:
    """Compute normalized [0, 1] resource headroom score from observed resources ONLY."""
    obs = entry.observed_dispatchable_resources
    extra = request.additional_resource_requirements
    components: Dict[str, float] = {}

    # 1. Required bed type availability headroom (saturating reference targets).
    if request.required_bed_type == BedType.GENERAL:
        ref_target = max(15, extra.min_available_general_beds * 3)
        components["general_beds_headroom"] = min(1.0, obs.available_general_beds / ref_target)
    elif request.required_bed_type == BedType.ICU:
        ref_target = max(5, extra.min_available_icu_beds * 3)
        components["icu_beds_headroom"] = min(1.0, obs.available_icu_beds / ref_target)
    else:
        ref_target = max(5, extra.min_available_emergency_beds * 3)
        components["emergency_beds_headroom"] = min(1.0, obs.available_emergency_beds / ref_target)

    # 2. Additional ICU / ventilator headroom when requested.
    if request.requires_icu and "icu_beds_headroom" not in components:
        ref_target = max(5, extra.min_available_icu_beds * 3)
        components["icu_beds_headroom"] = min(1.0, obs.available_icu_beds / ref_target)
    if request.requires_ventilator:
        ref_target = max(4, extra.min_available_ventilators * 2)
        components["ventilators_headroom"] = min(1.0, obs.available_ventilators / ref_target)

    # 3. Required specialty staff headroom.
    seen_cols = set()
    for spec in request.all_required_specialties:
        for res_col in SPECIALTY_STAFF_REQUIREMENTS[spec.value]:
            if res_col in seen_cols or res_col in ("available_icu_beds", "available_ventilators"):
                continue
            seen_cols.add(res_col)
            ref_target = 4.0 if res_col == "emergency_doctors_on_duty" else 2.0
            components[f"{res_col}_headroom"] = min(1.0, float(getattr(obs, res_col)) / ref_target)

    # 4. Explicit additional staffing minimums when specified.
    if extra.min_emergency_doctors > 0 and "emergency_doctors_on_duty_headroom" not in components:
        components["emergency_doctors_on_duty_headroom"] = min(
            1.0, obs.emergency_doctors_on_duty / max(4, extra.min_emergency_doctors * 2)
        )
    if extra.min_nurses > 0:
        components["nurses_on_duty_headroom"] = min(
            1.0, obs.nurses_on_duty / max(10, extra.min_nurses * 2)
        )
    if (extra.requires_emergency_team or extra.min_emergency_teams > 0) and "emergency_teams_available_headroom" not in components:
        components["emergency_teams_available_headroom"] = min(
            1.0, obs.emergency_teams_available / max(2, extra.min_emergency_teams * 2)
        )

    score = sum(components.values()) / len(components) if components else 0.0
    rounded_components = {k: round(v, 4) for k, v in components.items()}
    return min(1.0, max(0.0, score)), rounded_components


def _check_fresh_valid_resources(
    request: PatientDispatchRequest,
    entry: ExtractedHospitalEntry,
    max_resource_staleness_minutes: int,
) -> Optional[str]:
    obs = entry.observed_dispatchable_resources
    if obs is None:
        return "MISSING_RESOURCE_OBJECT"
    res_ts = getattr(obs, "resource_timestamp_utc", None)
    res_age = getattr(obs, "resource_age_minutes", None)
    res_status = getattr(obs, "resource_status", None)
    if res_ts is None or res_age is None or res_status is None:
        return "MISSING_RESOURCE_METADATA"
    if getattr(obs, "is_forecast", None) is not False or getattr(obs, "is_confirmed_live_availability", None) is not False:
        return "INVALID_RESOURCE_PROVENANCE"
    if res_status == "Unavailable":
        return "RESOURCE_STATUS_UNAVAILABLE"

    req_ts = request.request_timestamp_utc.astimezone(timezone.utc)
    obs_ts = res_ts.astimezone(timezone.utc)
    computed_age = (req_ts - obs_ts).total_seconds() / 60.0
    if computed_age < 0 or max(float(res_age), computed_age) > float(max_resource_staleness_minutes):
        return "STALE_OR_FUTURE_RESOURCE_DATA"

    # Confirm core numeric counts are present, non-bool, non-negative ints.
    for col in (
        "available_general_beds", "available_icu_beds", "available_emergency_beds",
        "available_ventilators", "emergency_doctors_on_duty", "nurses_on_duty",
        "emergency_teams_available",
    ):
        val = getattr(obs, col, None)
        if val is None or isinstance(val, bool) or not isinstance(val, int) or val < 0:
            return f"MISSING_OR_INVALID_RESOURCE:{col}"
    return None


def rank_compatible_hospitals(
    request: PatientDispatchRequest,
    compatibility_report: MedicalCompatibilityReport,
    distance_report: HospitalDistanceReport,
    snapshot: Phase3HospitalSnapshot,
    weights: Optional[RankingWeights] = None,
    distance_scale_km: float = DEFAULT_DISTANCE_SCALE_KM,
    travel_time_minutes_by_hospital: Optional[Mapping[str, float]] = None,
    travel_time_verified_road_network: bool = False,
    travel_time_scale_minutes: float = DEFAULT_TRAVEL_TIME_SCALE_MINUTES,
    max_report_age_minutes: Optional[int] = None,
    max_resource_staleness_minutes: Optional[int] = None,
) -> HospitalRankingReport:
    """Rank strictly medically compatible hospitals with explainable normalized scores.

    If zero hospitals pass hard eligibility and freshness gates, returns
    ``ranking_status="NO_SUITABLE_HOSPITALS"`` with an empty ``ranked_hospitals``
    list and explicit warning (never fabricates or forces a candidate).
    """
    _, allowed_res_age = _validate_inputs(
        request=request,
        compatibility_report=compatibility_report,
        distance_report=distance_report,
        snapshot=snapshot,
        max_report_age_minutes=max_report_age_minutes,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
    )
    if distance_scale_km <= 0 or not math.isfinite(distance_scale_km):
        raise ValueError(f"distance_scale_km must be positive and finite, got {distance_scale_km}.")
    if travel_time_scale_minutes <= 0 or not math.isfinite(travel_time_scale_minutes):
        raise ValueError(
            f"travel_time_scale_minutes must be positive and finite, got {travel_time_scale_minutes}."
        )

    w = weights if weights is not None else RankingWeights()
    report_warnings: List[str] = [
        "SYNTHETIC_DATA_ONLY: Hospital availability, coordinates, and profiles are simulated, NOT live hospital data.",
        "HARD_GATE_SEPARATION: Medical compatibility and operational status are hard gates evaluated outside weighted scoring.",
        "NO_FORECAST_USED: Predicted occupancy/demand (forecast_t_plus_3h) was NOT used as confirmed capacity or ranking input.",
        "NO_AUTOMATIC_DISPATCH: This ranking is decision-support output only and does NOT allocate or dispatch a patient.",
    ]

    entries_by_id: Dict[str, ExtractedHospitalEntry] = {
        e.hospital_id: e for e in (*snapshot.eligible_hospitals, *snapshot.excluded_hospitals)
    }
    comp_by_id = {r.hospital_id: r for r in compatibility_report.results}
    dist_by_id = {r.hospital_id: r for r in distance_report.results}

    # Check if trustworthy road-network travel time data is supplied and complete for candidates.
    use_verified_travel_time = False
    if travel_time_minutes_by_hospital is not None:
        if not travel_time_verified_road_network:
            report_warnings.append(
                "UNVERIFIED_TRAVEL_TIME_IGNORED: travel_time_minutes_by_hospital was not marked as "
                "verified road-network data; falling back to straight-line Haversine distance."
            )
        else:
            candidate_check_ids = [
                hid for hid, c in comp_by_id.items() if c.is_medically_compatible
            ]
            all_present_valid = all(
                hid in travel_time_minutes_by_hospital
                and not isinstance(travel_time_minutes_by_hospital[hid], bool)
                and math.isfinite(float(travel_time_minutes_by_hospital[hid]))
                and float(travel_time_minutes_by_hospital[hid]) >= 0.0
                for hid in candidate_check_ids
            )
            if all_present_valid and candidate_check_ids:
                use_verified_travel_time = True
            else:
                report_warnings.append(
                    "INCOMPLETE_ROAD_TRAVEL_TIME: Verified road travel time did not cover all "
                    "compatible hospitals; falling back to straight-line Haversine distance."
                )

    if not use_verified_travel_time:
        report_warnings.append(
            "STRAIGHT_LINE_DISTANCE_ONLY: distance_score uses Haversine straight-line km, "
            "NOT actual road distance or ambulance travel time."
        )

    scored_candidates = []
    excluded: List[ExcludedFromRankingEntry] = []

    all_ids = sorted(set(comp_by_id) | set(dist_by_id))
    for hid in all_ids:
        comp = comp_by_id.get(hid)
        dist = dist_by_id.get(hid)
        entry = entries_by_id.get(hid)
        excl_reasons: List[str] = []

        if comp is None:
            excl_reasons.append("MISSING_COMPATIBILITY_RESULT")
        elif not comp.is_medically_compatible or comp.compatibility_status == "INELIGIBLE":
            excl_reasons.extend(comp.rejection_reasons or ["MEDICALLY_INELIGIBLE"])

        if dist is None:
            excl_reasons.append("MISSING_DISTANCE_RESULT")
        elif not dist.is_dispatch_candidate or dist.distance_km is None or not math.isfinite(dist.distance_km) or dist.distance_km < 0:
            excl_reasons.append("INVALID_OR_SKIPPED_DISTANCE")

        if entry is None:
            excl_reasons.append("MISSING_HOSPITAL_SNAPSHOT_ENTRY")
        else:
            op_status = entry.dispatch_assessment.operating_status
            if op_status not in OPERATIONAL_STATUS_SCORES:
                excl_reasons.append(f"OPERATING_STATUS_EXCLUDED:{op_status}")
            res_issue = _check_fresh_valid_resources(request, entry, allowed_res_age)
            if res_issue is not None:
                excl_reasons.append(res_issue)

        if excl_reasons:
            excluded.append(
                ExcludedFromRankingEntry(
                    hospital_id=hid,
                    reasons=list(dict.fromkeys(excl_reasons)),
                )
            )
            continue

        assert comp is not None and dist is not None and entry is not None and dist.distance_km is not None
        op_status = entry.dispatch_assessment.operating_status
        op_score = OPERATIONAL_STATUS_SCORES[op_status]
        res_score, res_components = _compute_resource_score(request, entry)

        travel_time_val: Optional[float] = None
        if use_verified_travel_time and travel_time_minutes_by_hospital is not None:
            travel_time_val = round(float(travel_time_minutes_by_hospital[hid]), 2)
            prox_score = 1.0 / (1.0 + travel_time_val / travel_time_scale_minutes)
            prox_label = f"road_travel_time={travel_time_val:.2f}min (scale={travel_time_scale_minutes}min)"
            is_straight_line = False
        else:
            prox_score = 1.0 / (1.0 + dist.distance_km / distance_scale_km)
            prox_label = f"haversine_straight_line={dist.distance_km:.2f}km (scale={distance_scale_km}km)"
            is_straight_line = True

        total_score = (
            w.distance_weight * prox_score
            + w.resource_weight * res_score
            + w.operational_status_weight * op_score
        )
        total_score = round(min(1.0, max(0.0, total_score)), 6)
        prox_score_r = round(prox_score, 6)
        res_score_r = round(res_score, 6)
        op_score_r = round(op_score, 6)

        item_warnings: List[str] = []
        if op_status == "Temporarily Limited":
            item_warnings.append(
                "TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP: Hospital is operating under a 50% dispatch restriction."
            )
        if is_straight_line:
            item_warnings.append(
                "STRAIGHT_LINE_DISTANCE_NOT_TRAVEL_TIME: Proximity reflects Haversine straight-line km, not ambulance ETA."
            )
        item_warnings.append("SYNTHETIC_RESOURCE_DATA_NOT_LIVE_CONFIRMED")

        explanation = (
            f"Hard medical compatibility passed ({comp.compatibility_status}). "
            f"total_score={total_score:.4f} = "
            f"{w.distance_weight:.2f}*{prox_score_r:.4f} [proximity: {prox_label}] + "
            f"{w.resource_weight:.2f}*{res_score_r:.4f} [observed_resources] + "
            f"{w.operational_status_weight:.2f}*{op_score_r:.4f} [status: {op_status}]."
        )

        score_components = {
            "weighted_distance_component": round(w.distance_weight * prox_score, 6),
            "weighted_resource_component": round(w.resource_weight * res_score, 6),
            "weighted_operational_status_component": round(w.operational_status_weight * op_score, 6),
            **res_components,
        }

        scored_candidates.append(
            (
                # Sort key: total DESC, unrestricted before restricted, prox metric ASC, resource DESC, id ASC
                (
                    -total_score,
                    0 if op_status == "Operational" else 1,
                    travel_time_val if (use_verified_travel_time and travel_time_val is not None) else dist.distance_km,
                    -res_score_r,
                    hid,
                ),
                {
                    "hospital_id": hid,
                    "total_score": total_score,
                    "resource_score": res_score_r,
                    "distance_score": prox_score_r,
                    "operational_status_score": op_score_r,
                    "compatibility_status": comp.compatibility_status,
                    "operating_status": op_status,
                    "dispatch_capacity_factor": entry.dispatch_assessment.dispatch_capacity_factor,
                    "distance_km": dist.distance_km,
                    "travel_time_minutes": travel_time_val,
                    "travel_time_used": use_verified_travel_time,
                    "is_straight_line_distance": is_straight_line,
                    "score_components": score_components,
                    "ranking_explanation": explanation,
                    "warnings": item_warnings,
                },
            )
        )

    scored_candidates.sort(key=lambda item: item[0])
    ranked_hospitals: List[RankedHospitalEntry] = [
        RankedHospitalEntry(rank=rank_idx, **data)
        for rank_idx, (_, data) in enumerate(scored_candidates, start=1)
    ]

    if not ranked_hospitals:
        ranking_status: Literal["RANKED", "NO_SUITABLE_HOSPITALS"] = "NO_SUITABLE_HOSPITALS"
        report_warnings.append(
            "NO_SUITABLE_HOSPITALS: Zero hospitals satisfied all hard eligibility, freshness, and distance gates."
        )
    else:
        ranking_status = "RANKED"

    restricted_count = sum(1 for r in ranked_hospitals if r.compatibility_status == "COMPATIBLE_RESTRICTED")

    return HospitalRankingReport(
        patient_id=request.patient_id,
        emergency_id=request.emergency_id,
        request_timestamp_utc=request.request_timestamp_utc,
        report_as_of_timestamp_utc=snapshot.freshness.report_as_of_timestamp_utc,
        ranking_status=ranking_status,
        weights_used=w,
        distance_scale_km=distance_scale_km,
        travel_time_scale_minutes=travel_time_scale_minutes,
        travel_time_used=use_verified_travel_time,
        is_straight_line_distance=not use_verified_travel_time,
        total_evaluated=len(all_ids),
        ranked_count=len(ranked_hospitals),
        restricted_ranked_count=restricted_count,
        excluded_count=len(excluded),
        ranked_hospital_ids=[r.hospital_id for r in ranked_hospitals],
        ranked_hospitals=ranked_hospitals,
        excluded_from_ranking=excluded,
        warnings=report_warnings,
    )
