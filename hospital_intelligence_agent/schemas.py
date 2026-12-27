"""Pydantic v2 contracts for the MediFlow Hospital Intelligence Agent.

Predicted occupancy/demand (``forecast_t_plus_3h``) and current dispatchable
resources (``observed_dispatchable_resources``) are modeled as distinct,
strictly typed sub-objects so downstream agents cannot confuse the two.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

OperatingStatus = Literal["Operational", "Temporarily Limited", "Completely Unavailable"]
ResourceStatus = Literal["Available", "Limited", "Critical", "Unavailable"]
DispatchStatus = Literal[
    "ELIGIBLE",
    "ELIGIBLE_RESTRICTED",
    "EXCLUDED_UNAVAILABLE",
    "EXCLUDED_MEDICAL_INCOMPATIBILITY",
    "EXCLUDED_INSUFFICIENT_RESOURCES",
]
SpecialtyName = Literal[
    "cardiology",
    "neurology",
    "trauma_care",
    "orthopaedics",
    "emergency_care",
    "critical_care",
]
SurgeRiskLevel = Literal["LOW", "MODERATE", "HIGH", "CRITICAL", "NOT_APPLICABLE_UNAVAILABLE"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DispatchRequestConstraints(_StrictModel):
    """Caller-supplied hard compatibility requirements.

    This agent never diagnoses patients or determines clinical severity; it only
    evaluates explicit structured capability and resource constraints supplied
    by an upstream workflow or human operator.
    """

    required_specialties: List[SpecialtyName] = Field(default_factory=list)
    require_staff_on_duty_for_specialties: bool = True
    requires_icu: bool = False
    requires_ventilator: bool = False
    requires_emergency_team: bool = False
    min_available_general_beds: int = Field(default=0, ge=0)
    min_available_icu_beds: int = Field(default=0, ge=0)
    min_available_emergency_beds: int = Field(default=0, ge=0)
    min_available_ventilators: int = Field(default=0, ge=0)
    min_emergency_doctors: int = Field(default=0, ge=0)
    min_nurses: int = Field(default=0, ge=0)
    min_emergency_teams: int = Field(default=0, ge=0)

    @field_validator("required_specialties")
    @classmethod
    def _deduplicate_specialties(cls, value: List[SpecialtyName]) -> List[SpecialtyName]:
        # Preserve order while removing duplicates.
        return list(dict.fromkeys(value))


class DataProvenance(_StrictModel):
    is_synthetic: Literal[True] = True
    data_source: str = "synthetic_simulator"
    is_live_hospital_data: Literal[False] = False
    models_retrained: Literal[False] = False
    disclaimer: str


class SpecialtyCapabilities(_StrictModel):
    offers_cardiology: bool
    offers_neurology: bool
    offers_trauma_care: bool
    offers_orthopaedics: bool
    offers_emergency_care: bool
    offers_critical_care: bool


class HospitalProfile(_StrictModel):
    hospital_id: str
    hospital_name: str
    hospital_type: Literal["Community", "Regional", "Tertiary"]
    city: str
    state: str
    latitude: float
    longitude: float
    address: str
    hospital_contact: str
    total_bed_capacity: int = Field(ge=0)
    general_bed_capacity: int = Field(ge=0)
    icu_bed_capacity: int = Field(ge=0)
    emergency_bed_capacity: int = Field(ge=0)
    ventilator_capacity: int = Field(ge=0)
    operational_general_beds: int = Field(ge=0)
    operational_icu_beds: int = Field(ge=0)
    reserved_beds_total: int = Field(ge=0)
    blocked_beds_total: int = Field(ge=0)
    specialties: SpecialtyCapabilities


class ObservedDispatchableResources(_StrictModel):
    """Current simulated dispatchable resources at ``resource_timestamp_utc``.

    Strictly separate from ML predictions. Not live confirmed hospital availability.
    """

    is_forecast: Literal[False] = False
    is_confirmed_live_availability: Literal[False] = False
    is_synthetic: Literal[True] = True
    data_source: str
    resource_timestamp_utc: datetime
    resource_age_minutes: float = Field(ge=0.0)
    resource_status: ResourceStatus
    dispatch_cap_factor_applied: float = Field(ge=0.0, le=1.0)
    cap_enforced_against_raw_feed: bool = False

    # Effective dispatchable counts after operating-status restrictions.
    available_general_beds: int = Field(ge=0)
    available_icu_beds: int = Field(ge=0)
    available_emergency_beds: int = Field(ge=0)
    available_ventilators: int = Field(ge=0)
    total_ventilators: int = Field(ge=0)
    cardiologists_on_duty: int = Field(ge=0)
    neurologists_on_duty: int = Field(ge=0)
    orthopaedic_specialists_on_duty: int = Field(ge=0)
    trauma_specialists_on_duty: int = Field(ge=0)
    emergency_doctors_on_duty: int = Field(ge=0)
    nurses_on_duty: int = Field(ge=0)
    emergency_teams_available: int = Field(ge=0)

    # Current occupancy-table values exposed separately for audit transparency.
    current_occupied_general_beds: int = Field(ge=0)
    current_occupied_icu_beds: int = Field(ge=0)
    current_emergency_ward_occupancy: int = Field(ge=0)
    pre_restriction_occupancy_available_general_beds: int = Field(ge=0)
    pre_restriction_occupancy_available_icu_beds: int = Field(ge=0)


class ForecastTPlus3H(_StrictModel):
    """Three-hour ahead XGBoost forecasts strictly separated from current availability."""

    is_forecast: Literal[True] = True
    is_confirmed_availability: Literal[False] = False
    is_synthetic: Literal[True] = True
    forecast_origin_timestamp_utc: datetime
    occupancy_target_timestamp_utc: datetime
    demand_target_start_timestamp_utc: datetime
    demand_target_end_timestamp_utc: datetime

    predicted_occupied_general_beds_raw: float = Field(ge=0.0)
    predicted_occupied_general_beds_rounded: int = Field(ge=0)
    predicted_occupied_icu_beds_raw: float = Field(ge=0.0)
    predicted_occupied_icu_beds_rounded: int = Field(ge=0)
    predicted_emergency_arrivals_next_3h_raw: float = Field(ge=0.0)
    predicted_emergency_arrivals_next_3h_rounded: int = Field(ge=0)

    # Advisory utilization metrics relative to operational bed capacity (never confirmed beds).
    projected_general_utilization_ratio: float = Field(ge=0.0)
    projected_icu_utilization_ratio: float = Field(ge=0.0)
    general_forecast_exceeds_operational_cap: bool = False
    icu_forecast_exceeds_operational_cap: bool = False
    advisory_surge_risk_indicator: SurgeRiskLevel


class SpecialtyCheckResult(_StrictModel):
    required_specialties: List[SpecialtyName] = Field(default_factory=list)
    all_required_offered: bool = True
    all_required_staff_available: bool = True
    missing_specialties: List[SpecialtyName] = Field(default_factory=list)
    unavailable_specialty_resources: List[str] = Field(default_factory=list)


class DispatchAssessment(_StrictModel):
    dispatch_eligible: bool
    dispatch_status: DispatchStatus
    operating_status: OperatingStatus
    dispatch_capacity_factor: float = Field(ge=0.0, le=1.0)
    active_restrictions: List[str] = Field(default_factory=list)
    exclusion_reasons: List[str] = Field(default_factory=list)
    specialty_check: SpecialtyCheckResult
    resource_warnings: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _enforce_unavailable_never_eligible(self) -> "DispatchAssessment":
        if self.operating_status == "Completely Unavailable" and self.dispatch_eligible:
            raise ValueError("Completely Unavailable hospitals can never be dispatch_eligible=True")
        if self.operating_status == "Temporarily Limited" and self.dispatch_capacity_factor > 0.50:
            raise ValueError("Temporarily Limited hospitals must enforce <= 0.50 dispatch_capacity_factor")
        if self.dispatch_eligible and self.exclusion_reasons:
            raise ValueError("Eligible hospitals cannot have non-empty exclusion_reasons")
        if not self.dispatch_eligible and not self.exclusion_reasons:
            raise ValueError("Excluded hospitals must specify at least one exclusion_reason")
        return self


class HospitalIntelligenceRecord(_StrictModel):
    profile: HospitalProfile
    dispatch_assessment: DispatchAssessment
    observed_dispatchable_resources: ObservedDispatchableResources
    forecast_t_plus_3h: ForecastTPlus3H
    availability_vs_forecast_note: str = (
        "Dispatch eligibility uses observed_dispatchable_resources and hard capability/status gates. "
        "forecast_t_plus_3h is a synthetic advisory ML projection only and is NOT confirmed bed availability."
    )


class IntelligenceSummary(_StrictModel):
    total_hospitals: int
    operational_count: int
    temporarily_limited_count: int
    completely_unavailable_count: int
    eligible_count: int
    eligible_restricted_count: int
    excluded_count: int
    eligible_hospital_ids: List[str]
    restricted_eligible_hospital_ids: List[str]
    excluded_hospital_ids: List[str]
    unavailable_hospital_ids: List[str]


class ModelArtifactMetadata(_StrictModel):
    model_name: str
    target_column: str
    artifact_path: str
    test_cutoff_utc: str
    feature_count: int
    synthetic_only: Literal[True] = True
    selected_hyperparameters: Dict[str, object]


class HospitalIntelligenceReport(_StrictModel):
    schema_version: str
    generated_at_utc: datetime
    as_of_timestamp_utc: datetime
    forecast_horizon_hours: int = 3
    max_resource_staleness_minutes: int = Field(ge=0)
    data_provenance: DataProvenance
    request_constraints_applied: Optional[DispatchRequestConstraints] = None
    feature_columns_used: List[str]
    models_loaded: List[ModelArtifactMetadata]
    model_caveats: List[str]
    safety_notices: List[str]
    summary: IntelligenceSummary
    hospitals: List[HospitalIntelligenceRecord]

    @model_validator(mode="after")
    def _validate_global_invariants(self) -> "HospitalIntelligenceReport":
        if len(self.hospitals) != 50:
            raise ValueError(f"Expected 50 hospital intelligence records, got {len(self.hospitals)}")
        if len(self.feature_columns_used) != 35:
            raise ValueError(f"Expected exactly 35 feature columns, got {len(self.feature_columns_used)}")
        eligible_set = set(self.summary.eligible_hospital_ids)
        unavailable_set = set(self.summary.unavailable_hospital_ids)
        if eligible_set & unavailable_set:
            raise ValueError("Completely Unavailable hospitals must never appear in eligible_hospital_ids")
        for record in self.hospitals:
            if record.dispatch_assessment.operating_status == "Completely Unavailable":
                if record.dispatch_assessment.dispatch_eligible:
                    raise ValueError(f"Unavailable hospital {record.profile.hospital_id} marked eligible")
                if record.profile.hospital_id in eligible_set:
                    raise ValueError(f"Unavailable hospital {record.profile.hospital_id} in eligible_hospital_ids")
        return self
