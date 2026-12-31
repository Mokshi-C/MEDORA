"""Configuration, paths, schemas, and safety constants for the Hospital Intelligence Agent.

All paths point to read-only Phase 1 and Phase 2 artifacts under ``mediflow_output/``.
This module never modifies existing datasets, model files, or training scripts.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / "mediflow_output"
DEFAULT_DATASETS_DIR = DEFAULT_OUTPUT_ROOT / "datasets"
DEFAULT_MODELS_DIR = DEFAULT_OUTPUT_ROOT / "models"
DEFAULT_REPORTS_DIR = DEFAULT_OUTPUT_ROOT / "reports"
DEFAULT_INTELLIGENCE_OUTPUT_PATH = (
    PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
)

SCHEMA_VERSION = "1.0.0"
EXPECTED_HOSPITAL_COUNT = 50
EXPECTED_HOSPITAL_IDS: Tuple[str, ...] = tuple(f"H{i:03d}" for i in range(1, EXPECTED_HOSPITAL_COUNT + 1))
FORECAST_HORIZON_HOURS = 3
MIN_HISTORY_HOURS = 24  # Required to populate lag24 and roll24 features without NaNs.
LIMITED_DISPATCH_FACTOR = 0.50
DEFAULT_MAX_RESOURCE_STALENESS_MINUTES = 0  # Exact UTC origin timestamp match required by default.

DATASET_FILENAMES: Dict[str, str] = {
    "master": "synthetic_hospital_master.csv",
    "beds": "synthetic_bed_occupancy.csv",
    "demand": "synthetic_emergency_demand.csv",
    "resources": "synthetic_hospital_resource_availability.csv",
}

MODEL_FILENAMES: Dict[str, str] = {
    "general_beds": "general_beds_xgboost_pipeline.joblib",
    "icu_beds": "icu_beds_xgboost_pipeline.joblib",
    "emergency_demand": "emergency_demand_xgboost_pipeline.joblib",
}

MODEL_EXPECTED_TARGETS: Dict[str, str] = {
    "general_beds": "target_general_beds_t_plus_3",
    "icu_beds": "target_icu_beds_t_plus_3",
    "emergency_demand": "target_emergency_next_3h",
}

MASTER_COLUMNS: List[str] = [
    "hospital_id", "hospital_name", "hospital_type",
    "offers_cardiology", "offers_neurology", "offers_trauma_care",
    "offers_orthopaedics", "offers_emergency_care", "offers_critical_care",
    "city", "state", "latitude", "longitude", "address",
    "total_bed_capacity", "general_bed_capacity", "icu_bed_capacity",
    "emergency_bed_capacity", "ventilator_capacity", "hospital_contact",
    "operating_status", "is_synthetic",
]

BED_COLUMNS: List[str] = [
    "hospital_id", "timestamp", "hospital_type", "total_general_beds",
    "operational_general_beds", "occupied_general_beds", "available_general_beds",
    "total_icu_beds", "operational_icu_beds", "occupied_icu_beds",
    "available_icu_beds", "reserved_beds", "blocked_beds",
    "emergency_ward_occupancy", "day_of_week", "hour", "is_weekend", "is_synthetic",
]

DEMAND_COLUMNS: List[str] = [
    "hospital_id", "timestamp", "emergency_arrivals", "cardiac_cases", "trauma_cases",
    "respiratory_cases", "neurological_cases", "other_emergency_cases",
    "previous_hour_arrivals", "previous_3_hour_arrivals", "previous_24_hour_arrivals",
    "day_of_week", "hour", "is_weekend", "is_synthetic",
]

RESOURCE_COLUMNS: List[str] = [
    "timestamp", "hospital_id", "operational_status", "available_general_beds",
    "available_icu_beds", "available_emergency_beds", "available_ventilators",
    "total_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
    "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
    "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
    "resource_status", "data_source", "is_synthetic",
]

RESOURCE_NUMERIC_COLUMNS: List[str] = [
    "available_general_beds", "available_icu_beds", "available_emergency_beds",
    "available_ventilators", "total_ventilators", "cardiologists_on_duty",
    "neurologists_on_duty", "orthopaedic_specialists_on_duty",
    "trauma_specialists_on_duty", "emergency_doctors_on_duty",
    "nurses_on_duty", "emergency_teams_available",
]

ALLOCATABLE_RESOURCE_COLUMNS: List[str] = [
    "available_general_beds", "available_icu_beds", "available_emergency_beds",
    "available_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
    "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
    "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
]

OPERATING_STATUSES: Tuple[str, ...] = (
    "Operational",
    "Temporarily Limited",
    "Completely Unavailable",
)

RESOURCE_STATUSES: Tuple[str, ...] = (
    "Available",
    "Limited",
    "Critical",
    "Unavailable",
)

# Exact 35 training features in exact Phase 2 order.
CATEGORICAL_FEATURES: List[str] = ["hospital_id", "hospital_type"]
NUMERIC_FEATURES: List[str] = [
    "total_general_beds", "operational_general_beds", "occupied_general_beds",
    "available_general_beds", "total_icu_beds", "operational_icu_beds",
    "occupied_icu_beds", "available_icu_beds", "reserved_beds", "blocked_beds",
    "emergency_ward_occupancy", "hour", "day_of_week", "is_weekend",
    "gen_occ_lag1", "gen_occ_lag3", "gen_occ_lag24",
    "gen_occ_roll6_including_t", "gen_occ_roll24_including_t",
    "icu_occ_lag1", "icu_occ_lag3", "icu_occ_lag24",
    "icu_occ_roll6_including_t", "icu_occ_roll24_including_t",
    "emergency_arrivals", "previous_hour_arrivals",
    "previous_3_hour_arrivals", "previous_24_hour_arrivals",
    "cardiac_cases", "trauma_cases", "respiratory_cases",
    "neurological_cases", "other_emergency_cases",
]
EXPECTED_FEATURES: List[str] = CATEGORICAL_FEATURES + NUMERIC_FEATURES

SPECIALTY_CAPABILITY_COLUMN: Dict[str, str] = {
    "cardiology": "offers_cardiology",
    "neurology": "offers_neurology",
    "trauma_care": "offers_trauma_care",
    "orthopaedics": "offers_orthopaedics",
    "emergency_care": "offers_emergency_care",
    "critical_care": "offers_critical_care",
}

SPECIALTY_STAFF_REQUIREMENTS: Dict[str, Tuple[str, ...]] = {
    "cardiology": ("cardiologists_on_duty",),
    "neurology": ("neurologists_on_duty",),
    "trauma_care": ("trauma_specialists_on_duty",),
    "orthopaedics": ("orthopaedic_specialists_on_duty",),
    "emergency_care": ("emergency_doctors_on_duty", "emergency_teams_available"),
    "critical_care": ("available_icu_beds", "available_ventilators"),
}

SAFETY_DISCLAIMER = (
    "SYNTHETIC DEMONSTRATION DATA ONLY. Records, resource availability, and ML forecasts "
    "are generated from a synthetic simulator and are NOT live hospital data, confirmed "
    "availability, medical advice, or clinical suitability assessments. This agent does "
    "not diagnose patients or determine clinical severity."
)

DEFAULT_MODEL_CAVEATS: List[str] = [
    "general_beds XGBoost model achieved synthetic test MAE 1.2360 vs. persistence baseline 1.2160 (RMSE 1.7265 vs. 1.7579).",
    "icu_beds XGBoost model achieved synthetic test MAE 0.1706 vs. persistence baseline 0.1201 (RMSE 0.3165 vs. 0.3467); 88% of ICU targets are unchanged over 3h.",
    "emergency_demand XGBoost model beats the 4-week same-weekday/hour baseline across all 50 hospitals (MAE 2.8497 vs. 3.1262) but exhibits a ~+0.42 mean positive bias due to an unmodeled 90-day synthetic seasonal cycle.",
    "All ML outputs are forecast estimates ONLY and must NEVER replace observed_dispatchable_resources or override hard operating-status and specialty gates.",
]
