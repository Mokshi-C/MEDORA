"""Phase 4 Step 4.4: Geographic Distance Calculation Engine.

Calculates straight-line great-circle distance (km) via the Haversine formula
between a patient's emergency coordinates and medically compatible hospitals.

Safety & architectural guarantees:
- Distance is straight-line geographic distance, NOT road distance or ambulance
  travel time.
- Candidate distances are calculated ONLY for hospitals that passed Step 4.3
  medical compatibility. Ineligible hospitals remain in the audit output with
  ``distance_km=None`` and ``is_dispatch_candidate=False`` — distance can NEVER
  make a medically incompatible hospital eligible.
- Designed around a pluggable ``DistanceCalculator`` protocol so road-network
  routing / travel-time estimators can be introduced later without altering
  medical compatibility logic.
- NO ranking, NO distance-sorting, NO weighted scoring, NO OR-Tools, NO dispatch.
- Preserves synthetic coordinate provenance warnings.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Dict, List, Literal, Mapping, Optional, Protocol, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hospital_intelligence_agent.schemas import HospitalProfile

from .compatibility import MedicalCompatibilityReport
from .phase3_bridge import Phase3HospitalSnapshot
from .schemas import PatientDispatchRequest

# IUGG Earth mean radius in kilometres.
EARTH_MEAN_RADIUS_KM = 6371.0088
KM_TO_MILES = 0.621371192237334
KM_TO_METERS = 1000.0

DistanceStatus = Literal["CALCULATED", "CALCULATED_RESTRICTED", "SKIPPED_INELIGIBLE"]
DistanceUnit = Literal["km", "m", "miles"]


class DistanceCalculationError(ValueError):
    """Base error for geographic distance calculation failures."""


class InvalidCoordinateError(DistanceCalculationError):
    """Raised when latitude or longitude is missing, non-numeric, non-finite, or out of range."""


class DistanceInputMismatchError(DistanceCalculationError):
    """Raised when request, compatibility report, and hospital locations do not align."""


class DistanceCalculator(Protocol):
    """Extension point for future road-network travel-time/distance calculators."""

    @property
    def method_name(self) -> str: ...

    @property
    def is_straight_line(self) -> bool: ...

    def compute_km(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
    ) -> float: ...


def validate_coordinates(lat: object, lon: object, label: str = "coordinate") -> Tuple[float, float]:
    """Strictly validate geographic coordinates (finite, lat in [-90, 90], lon in [-180, 180])."""
    if lat is None or lon is None:
        raise InvalidCoordinateError(f"Missing {label}: latitude={lat!r}, longitude={lon!r}.")
    if isinstance(lat, bool) or isinstance(lon, bool):
        raise InvalidCoordinateError(f"Boolean is not a valid {label}: latitude={lat!r}, longitude={lon!r}.")
    try:
        lat_f = float(lat)  # type: ignore[arg-type]
        lon_f = float(lon)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise InvalidCoordinateError(
            f"Non-numeric {label}: latitude={lat!r}, longitude={lon!r}."
        ) from exc
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        raise InvalidCoordinateError(
            f"Non-finite {label}: latitude={lat_f!r}, longitude={lon_f!r}."
        )
    if not (-90.0 <= lat_f <= 90.0):
        raise InvalidCoordinateError(
            f"Invalid {label} latitude {lat_f}: must be within [-90, 90]."
        )
    if not (-180.0 <= lon_f <= 180.0):
        raise InvalidCoordinateError(
            f"Invalid {label} longitude {lon_f}: must be within [-180, 180]."
        )
    return lat_f, lon_f


def haversine_distance_km(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
    earth_radius_km: float = EARTH_MEAN_RADIUS_KM,
) -> float:
    """Compute great-circle straight-line distance in km using the Haversine formula."""
    if not math.isfinite(earth_radius_km) or earth_radius_km <= 0:
        raise ValueError(f"earth_radius_km must be positive and finite, got {earth_radius_km}.")
    a_lat, a_lon = validate_coordinates(lat1, lon1, label="origin")
    b_lat, b_lon = validate_coordinates(lat2, lon2, label="destination")

    phi1 = math.radians(a_lat)
    phi2 = math.radians(b_lat)
    d_phi = math.radians(b_lat - a_lat)
    d_lambda = math.radians(b_lon - a_lon)

    sin_dphi = math.sin(d_phi / 2.0)
    sin_dlam = math.sin(d_lambda / 2.0)
    a = sin_dphi * sin_dphi + math.cos(phi1) * math.cos(phi2) * sin_dlam * sin_dlam
    # Clamp floating-point rounding drift strictly inside [0, 1].
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return earth_radius_km * c


def convert_distance(distance_km: float, target_unit: DistanceUnit) -> float:
    """Convert a non-negative distance in kilometres to ``km``, ``m``, or ``miles``."""
    if isinstance(distance_km, bool) or not math.isfinite(distance_km) or distance_km < 0:
        raise ValueError(f"distance_km must be finite and >= 0, got {distance_km!r}.")
    if target_unit == "km":
        return float(distance_km)
    if target_unit == "m":
        return float(distance_km) * KM_TO_METERS
    if target_unit == "miles":
        return float(distance_km) * KM_TO_MILES
    raise ValueError(f"Unsupported distance unit: {target_unit!r}")


class HaversineDistanceCalculator:
    """Default straight-line great-circle distance calculator."""

    def __init__(self, earth_radius_km: float = EARTH_MEAN_RADIUS_KM) -> None:
        self.earth_radius_km = earth_radius_km

    @property
    def method_name(self) -> str:
        return "haversine_great_circle"

    @property
    def is_straight_line(self) -> bool:
        return True

    def compute_km(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
    ) -> float:
        return haversine_distance_km(
            origin_lat, origin_lon, dest_lat, dest_lon, earth_radius_km=self.earth_radius_km
        )


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HospitalDistanceResult(_StrictModel):
    """Per-hospital distance result preserving compatibility and provenance."""

    hospital_id: str
    latitude: float
    longitude: float
    distance_km: Optional[float] = Field(default=None, ge=0.0)
    distance_status: DistanceStatus
    calculation_method: str
    compatibility_status: Literal["COMPATIBLE", "COMPATIBLE_RESTRICTED", "INELIGIBLE"]
    is_dispatch_candidate: bool
    is_straight_line_distance: bool = True
    is_road_travel_time: Literal[False] = False
    is_synthetic_coordinates: Literal[True] = True

    @model_validator(mode="after")
    def _enforce_ineligible_not_candidate(self) -> "HospitalDistanceResult":
        if self.compatibility_status == "INELIGIBLE":
            if self.is_dispatch_candidate:
                raise ValueError(
                    f"Medically ineligible hospital {self.hospital_id} cannot become a dispatch candidate via distance."
                )
            if self.distance_km is not None or self.distance_status != "SKIPPED_INELIGIBLE":
                raise ValueError(
                    f"Ineligible hospital {self.hospital_id} must not receive a candidate distance_km."
                )
        else:
            if not self.is_dispatch_candidate or self.distance_km is None:
                raise ValueError(
                    f"Compatible hospital {self.hospital_id} must have is_dispatch_candidate=True and distance_km set."
                )
        return self


class HospitalDistanceReport(_StrictModel):
    """Structured output of Step 4.4 (deterministically sorted by ``hospital_id``, NOT ranked)."""

    patient_id: str
    emergency_id: str
    request_timestamp_utc: datetime
    patient_latitude: float
    patient_longitude: float
    calculation_method: str
    earth_radius_km: float = EARTH_MEAN_RADIUS_KM
    is_straight_line_distance: bool = True
    is_road_travel_time: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    ranking_performed: Literal[False] = False
    automatic_dispatch_performed: Literal[False] = False
    distance_warnings: List[str]
    total_hospitals: int = Field(ge=0)
    candidate_count: int = Field(ge=0)
    restricted_candidate_count: int = Field(ge=0)
    ineligible_skipped_count: int = Field(ge=0)
    candidate_hospital_ids: List[str]
    restricted_candidate_hospital_ids: List[str]
    ineligible_hospital_ids: List[str]
    results: List[HospitalDistanceResult]


LocationSource = Union[Phase3HospitalSnapshot, Mapping[str, HospitalProfile]]


def _extract_profiles(
    request: PatientDispatchRequest,
    compatibility_report: MedicalCompatibilityReport,
    hospital_locations: LocationSource,
) -> Dict[str, HospitalProfile]:
    if isinstance(hospital_locations, Phase3HospitalSnapshot):
        if (
            hospital_locations.patient_id != request.patient_id
            or hospital_locations.emergency_id != request.emergency_id
        ):
            raise DistanceInputMismatchError(
                f"Snapshot identity ({hospital_locations.patient_id}/{hospital_locations.emergency_id}) "
                f"does not match request ({request.patient_id}/{request.emergency_id})."
            )
        profiles: Dict[str, HospitalProfile] = {}
        for entry in (*hospital_locations.eligible_hospitals, *hospital_locations.excluded_hospitals):
            profiles[entry.hospital_id] = entry.profile
        return profiles

    if isinstance(hospital_locations, Mapping):
        return dict(hospital_locations)

    raise TypeError(
        f"hospital_locations must be Phase3HospitalSnapshot or Mapping[str, HospitalProfile], "
        f"got {type(hospital_locations).__name__}."
    )


def calculate_hospital_distances(
    request: PatientDispatchRequest,
    compatibility_report: MedicalCompatibilityReport,
    hospital_locations: LocationSource,
    calculator: Optional[DistanceCalculator] = None,
) -> HospitalDistanceReport:
    """Calculate straight-line distances for medically compatible hospitals only.

    Args:
        request: Validated ``PatientDispatchRequest`` carrying patient lat/lon.
        compatibility_report: Step 4.3 ``MedicalCompatibilityReport`` (hard gate).
        hospital_locations: ``Phase3HospitalSnapshot`` or mapping of ``hospital_id``
            to Phase 3 ``HospitalProfile`` objects containing real coordinate fields.
        calculator: Optional pluggable ``DistanceCalculator`` (defaults to Haversine).
    """
    if not isinstance(request, PatientDispatchRequest):
        raise TypeError(f"Expected PatientDispatchRequest, got {type(request).__name__}.")
    if not isinstance(compatibility_report, MedicalCompatibilityReport):
        raise TypeError(
            f"Expected MedicalCompatibilityReport, got {type(compatibility_report).__name__}."
        )
    if (
        compatibility_report.patient_id != request.patient_id
        or compatibility_report.emergency_id != request.emergency_id
    ):
        raise DistanceInputMismatchError(
            f"Compatibility report identity ({compatibility_report.patient_id}/{compatibility_report.emergency_id}) "
            f"does not match request ({request.patient_id}/{request.emergency_id})."
        )

    patient_lat, patient_lon = validate_coordinates(
        getattr(request, "latitude", None),
        getattr(request, "longitude", None),
        label="patient",
    )

    calc: DistanceCalculator = calculator if calculator is not None else HaversineDistanceCalculator()
    profiles = _extract_profiles(request, compatibility_report, hospital_locations)

    # Evaluate deterministically ordered by hospital_id (NO distance ranking here).
    ordered_comp = sorted(compatibility_report.results, key=lambda r: r.hospital_id)
    results: List[HospitalDistanceResult] = []
    candidate_ids: List[str] = []
    restricted_ids: List[str] = []
    ineligible_ids: List[str] = []

    for comp in ordered_comp:
        hid = comp.hospital_id
        if hid not in profiles:
            raise InvalidCoordinateError(
                f"Missing hospital location profile for hospital '{hid}'."
            )
        profile = profiles[hid]
        h_lat, h_lon = validate_coordinates(
            getattr(profile, "latitude", None),
            getattr(profile, "longitude", None),
            label=f"hospital {hid}",
        )

        if not comp.is_medically_compatible or comp.compatibility_status == "INELIGIBLE":
            ineligible_ids.append(hid)
            results.append(
                HospitalDistanceResult(
                    hospital_id=hid,
                    latitude=h_lat,
                    longitude=h_lon,
                    distance_km=None,
                    distance_status="SKIPPED_INELIGIBLE",
                    calculation_method=calc.method_name,
                    compatibility_status="INELIGIBLE",
                    is_dispatch_candidate=False,
                    is_straight_line_distance=calc.is_straight_line,
                )
            )
            continue

        dist_km = round(calc.compute_km(patient_lat, patient_lon, h_lat, h_lon), 4)
        if comp.compatibility_status == "COMPATIBLE_RESTRICTED":
            d_status: DistanceStatus = "CALCULATED_RESTRICTED"
            restricted_ids.append(hid)
        else:
            d_status = "CALCULATED"
        candidate_ids.append(hid)

        results.append(
            HospitalDistanceResult(
                hospital_id=hid,
                latitude=h_lat,
                longitude=h_lon,
                distance_km=dist_km,
                distance_status=d_status,
                calculation_method=calc.method_name,
                compatibility_status=comp.compatibility_status,
                is_dispatch_candidate=True,
                is_straight_line_distance=calc.is_straight_line,
            )
        )

    warnings = [
        "STRAIGHT_LINE_DISTANCE_ONLY: Haversine distance is great-circle geographic distance, NOT actual road distance, traffic delay, or ambulance travel time.",
        "SYNTHETIC_COORDINATES: Hospital coordinates are jittered synthetic city-center anchors from Phase 1, NOT real hospital premises.",
        "NO_RANKING_PERFORMED: Results are sorted deterministically by hospital_id; hospital scoring, OR-Tools optimization, and dispatch allocation are NOT performed in Step 4.4.",
    ]
    if not candidate_ids:
        warnings.append(
            "NO_DISTANCE_CANDIDATES: Zero medically compatible hospitals were available for candidate distance calculation."
        )

    return HospitalDistanceReport(
        patient_id=request.patient_id,
        emergency_id=request.emergency_id,
        request_timestamp_utc=request.request_timestamp_utc,
        patient_latitude=patient_lat,
        patient_longitude=patient_lon,
        calculation_method=calc.method_name,
        earth_radius_km=getattr(calc, "earth_radius_km", EARTH_MEAN_RADIUS_KM),
        is_straight_line_distance=calc.is_straight_line,
        distance_warnings=warnings,
        total_hospitals=len(results),
        candidate_count=len(candidate_ids),
        restricted_candidate_count=len(restricted_ids),
        ineligible_skipped_count=len(ineligible_ids),
        candidate_hospital_ids=candidate_ids,
        restricted_candidate_hospital_ids=restricted_ids,
        ineligible_hospital_ids=ineligible_ids,
        results=results,
    )
