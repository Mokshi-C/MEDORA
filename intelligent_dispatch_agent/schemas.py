"""Pydantic v2 patient dispatch request schemas for MediFlow Phase 4.

Safety & interoperability invariants:
- Specialty values mirror Phase 3 ``hospital_intelligence_agent.schemas.SpecialtyName``
  exactly (no invented Phase 3 fields or specialties).
- Bed types mirror Phase 3's three occupancy/availability categories
  (``general``, ``icu``, ``emergency``).
- Severity MUST be clinician-confirmed; LLMs/agents are forbidden from
  independently diagnosing patients or determining severity.
- Does NOT perform hospital ranking, routing, or OR-Tools optimization.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0.0"

_DISALLOWED_CLINICIAN_IDS = frozenset({
    "llm", "ai", "agent", "bot", "chatbot", "model", "gpt", "gemini",
    "claude", "auto", "automated", "system", "unknown", "none", "null", "n/a", "na",
})


class EmergencyCategory(str, Enum):
    """Emergency categories aligned with MediFlow synthetic demand case types."""

    CARDIAC = "cardiac"
    TRAUMA = "trauma"
    RESPIRATORY = "respiratory"
    NEUROLOGICAL = "neurological"
    ORTHOPAEDIC = "orthopaedic"
    GENERAL_EMERGENCY = "general_emergency"
    OTHER = "other"


class SeverityLevel(str, Enum):
    """Clinician-confirmed triage severity level. Must never be LLM-assigned."""

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"


class SpecialtyName(str, Enum):
    """Exact specialty names supported by Phase 3 ``HospitalIntelligenceReport``."""

    CARDIOLOGY = "cardiology"
    NEUROLOGY = "neurology"
    TRAUMA_CARE = "trauma_care"
    ORTHOPAEDICS = "orthopaedics"
    EMERGENCY_CARE = "emergency_care"
    CRITICAL_CARE = "critical_care"


class BedType(str, Enum):
    """Exact bed categories exposed by Phase 3 ``ObservedDispatchableResources``."""

    GENERAL = "general"
    ICU = "icu"
    EMERGENCY = "emergency"


class SeveritySource(str, Enum):
    """Permitted provenance for triage severity (explicitly excludes LLMs/AI)."""

    CLINICIAN_CONFIRMED = "clinician_confirmed"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class AdditionalResourceRequirements(_StrictModel):
    """Optional hard resource minimums aligned strictly with Phase 3 fields.

    Includes ``custom_requirements`` as a controlled extension hook for future
    Phase 4+ attributes without relaxing strict validation on core fields.
    """

    min_available_general_beds: int = Field(default=0, ge=0)
    min_available_icu_beds: int = Field(default=0, ge=0)
    min_available_emergency_beds: int = Field(default=0, ge=0)
    min_available_ventilators: int = Field(default=0, ge=0)
    requires_emergency_team: bool = False
    min_emergency_doctors: int = Field(default=0, ge=0)
    min_nurses: int = Field(default=0, ge=0)
    min_emergency_teams: int = Field(default=0, ge=0)
    require_staff_on_duty_for_specialties: bool = True
    operational_notes: Optional[str] = Field(
        default=None,
        description="Non-diagnostic operational/logistics notes only (e.g., stretcher access).",
    )
    custom_requirements: Dict[str, Any] = Field(
        default_factory=dict,
        description="Extensible container for future requirements without breaking core schema.",
    )


class PatientDispatchRequest(_StrictModel):
    """Validated patient request entering the MediFlow Intelligent Dispatch Agent.

    An upstream human clinician MUST confirm ``clinician_confirmed_severity`` and
    provide ``confirmed_by_clinician_id``. This schema rejects naive timestamps,
    out-of-range coordinates, duplicate/unknown specialties, contradictory bed/ICU
    flags, and any indication of LLM-determined diagnosis or severity.
    """

    schema_version: str = Field(default=SCHEMA_VERSION, min_length=1)
    patient_id: str = Field(min_length=1, max_length=128)
    emergency_id: str = Field(min_length=1, max_length=128)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    emergency_category: EmergencyCategory
    clinician_confirmed_severity: SeverityLevel
    severity_source: SeveritySource = SeveritySource.CLINICIAN_CONFIRMED
    confirmed_by_clinician_id: str = Field(
        min_length=1,
        max_length=128,
        description="Identifier of the human clinician confirming triage severity.",
    )
    llm_determined_severity: Literal[False] = False
    llm_diagnosed: Literal[False] = False
    required_specialty: SpecialtyName
    additional_required_specialties: List[SpecialtyName] = Field(default_factory=list)
    requires_icu: bool = False
    requires_ventilator: bool = False
    required_bed_type: BedType
    additional_resource_requirements: AdditionalResourceRequirements = Field(
        default_factory=AdditionalResourceRequirements
    )
    request_timestamp_utc: datetime
    is_synthetic: bool = True
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Extensible key-value metadata for future Phase 4+ integrations.",
    )

    @field_validator("patient_id", "emergency_id", "confirmed_by_clinician_id")
    @classmethod
    def _reject_blank_identifier(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Identifier must be a non-empty string.")
        return stripped

    @field_validator("confirmed_by_clinician_id")
    @classmethod
    def _reject_non_human_clinician_id(cls, value: str) -> str:
        if value.strip().lower() in _DISALLOWED_CLINICIAN_IDS:
            raise ValueError(
                f"confirmed_by_clinician_id '{value}' is not a valid human clinician identifier. "
                "LLMs/automated agents cannot confirm severity."
            )
        return value

    @field_validator("latitude", "longitude")
    @classmethod
    def _require_finite_coordinate(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Coordinate must be a finite number.")
        return float(value)

    @field_validator("request_timestamp_utc")
    @classmethod
    def _require_tz_aware_and_normalize_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                "request_timestamp_utc must be timezone-aware (e.g., '2025-06-29T20:00:00Z' or '+05:30')."
            )
        return value.astimezone(timezone.utc)

    @field_validator("additional_required_specialties")
    @classmethod
    def _deduplicate_additional_specialties(
        cls, value: List[SpecialtyName]
    ) -> List[SpecialtyName]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _validate_cross_field_consistency(self) -> "PatientDispatchRequest":
        # Remove primary specialty from additional list if duplicated there.
        if self.required_specialty in self.additional_required_specialties:
            raise ValueError(
                f"required_specialty '{self.required_specialty.value}' must not be repeated "
                "in additional_required_specialties."
            )
        # Prevent contradictory bed-type vs. ICU requirement combinations.
        if self.required_bed_type == BedType.ICU and not self.requires_icu:
            raise ValueError(
                "required_bed_type='icu' requires requires_icu=True."
            )
        if self.requires_icu and self.required_bed_type == BedType.GENERAL:
            raise ValueError(
                "requires_icu=True conflicts with required_bed_type='general'. "
                "Use 'icu' (or 'emergency' if awaiting ICU transfer)."
            )
        return self

    @property
    def all_required_specialties(self) -> List[SpecialtyName]:
        """Ordered unique list containing primary + additional required specialties."""
        return [self.required_specialty, *self.additional_required_specialties]

    def to_phase3_constraints_dict(self) -> Dict[str, Any]:
        """Return a dict matching Phase 3 ``DispatchRequestConstraints`` fields exactly.

        Does NOT invent or add fields beyond Phase 3's contract.
        """
        extra = self.additional_resource_requirements
        min_gen = extra.min_available_general_beds
        min_icu = extra.min_available_icu_beds
        min_ed = extra.min_available_emergency_beds

        # Ensure the chosen required_bed_type demands at least 1 available bed of that type.
        if self.required_bed_type == BedType.GENERAL:
            min_gen = max(min_gen, 1)
        elif self.required_bed_type == BedType.ICU:
            min_icu = max(min_icu, 1)
        elif self.required_bed_type == BedType.EMERGENCY:
            min_ed = max(min_ed, 1)

        min_vents = max(extra.min_available_ventilators, 1 if self.requires_ventilator else 0)
        min_teams = max(extra.min_emergency_teams, 1 if extra.requires_emergency_team else 0)

        return {
            "required_specialties": [s.value for s in self.all_required_specialties],
            "require_staff_on_duty_for_specialties": extra.require_staff_on_duty_for_specialties,
            "requires_icu": self.requires_icu,
            "requires_ventilator": self.requires_ventilator,
            "requires_emergency_team": extra.requires_emergency_team,
            "min_available_general_beds": min_gen,
            "min_available_icu_beds": min_icu,
            "min_available_emergency_beds": min_ed,
            "min_available_ventilators": min_vents,
            "min_emergency_doctors": extra.min_emergency_doctors,
            "min_nurses": extra.min_nurses,
            "min_emergency_teams": min_teams,
        }
