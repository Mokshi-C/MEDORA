#!/usr/bin/env python3
"""Reproducible synthetic MediFlow hospital data + forecasting pipeline.

All records are simulated. They are not actual hospital/patient records and are
not evidence of clinical suitability or real-world forecast accuracy.

Dataset-only Phase 1:
  python -m pip install numpy pandas
  python "mediflow_synthetic_pipeline (4).py" --dataset-only --output-dir mediflow_phase1_output

Full existing pipeline (including XGBoost training):
  python -m pip install numpy pandas scikit-learn xgboost joblib
  python "mediflow_synthetic_pipeline (4).py" --output-dir mediflow_output

The program creates four synthetic CSV datasets and validation/summary reports;
full mode additionally creates three prediction CSVs and tuned joblib pipelines.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd

# Dataset-only mode deliberately does not require model-training dependencies.
_MODEL_IMPORT_ERROR = None
try:
    import joblib
    from sklearn.compose import ColumnTransformer
    from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder
    from xgboost import XGBRegressor
except ImportError as exc:  # model dependencies are required only for full training mode
    _MODEL_IMPORT_ERROR = exc

SEED = 20261225
N_HOSPITALS = 50
N_DAYS = 180
WARMUP_HOURS = 24
START_UTC = pd.Timestamp("2025-01-01 00:00:00", tz="UTC")
TEST_DAYS = 30

BED_COLUMNS = [
    "hospital_id", "timestamp", "hospital_type", "total_general_beds",
    "operational_general_beds", "occupied_general_beds", "available_general_beds",
    "total_icu_beds", "operational_icu_beds", "occupied_icu_beds",
    "available_icu_beds", "reserved_beds", "blocked_beds",
    "emergency_ward_occupancy", "day_of_week", "hour", "is_weekend", "is_synthetic",
]
DEMAND_COLUMNS = [
    "hospital_id", "timestamp", "emergency_arrivals", "cardiac_cases", "trauma_cases",
    "respiratory_cases", "neurological_cases", "other_emergency_cases",
    "previous_hour_arrivals", "previous_3_hour_arrivals", "previous_24_hour_arrivals",
    "day_of_week", "hour", "is_weekend", "is_synthetic",
]

# Broad archetypes are deliberately stylized assumptions, not empirical estimates.
TYPE_CAPACITY = {
    "Community": ((65, 145), (6, 22), (0.54, 0.75), (0.34, 0.59), (1.2, 3.6)),
    "Regional": ((140, 290), (18, 42), (0.59, 0.80), (0.39, 0.65), (2.5, 6.5)),
    "Tertiary": ((250, 480), (35, 75), (0.63, 0.83), (0.45, 0.69), (4.5, 10.0)),
}

SPECIALTY_COLUMNS = [
    "offers_cardiology", "offers_neurology", "offers_trauma_care",
    "offers_orthopaedics", "offers_emergency_care", "offers_critical_care",
]
OPTIONAL_SPECIALTIES = [
    "offers_cardiology", "offers_neurology", "offers_trauma_care",
    "offers_orthopaedics", "offers_critical_care",
]
HOSPITAL_MASTER_COLUMNS = [
    "hospital_id", "hospital_name", "hospital_type", *SPECIALTY_COLUMNS,
    "city", "state", "latitude", "longitude", "address", "total_bed_capacity",
    "general_bed_capacity", "icu_bed_capacity", "emergency_bed_capacity",
    "ventilator_capacity", "hospital_contact", "operating_status", "is_synthetic",
]
RESOURCE_COLUMNS = [
    "timestamp", "hospital_id", "operational_status", "available_general_beds", "available_icu_beds",
    "available_emergency_beds", "available_ventilators", "total_ventilators",
    "cardiologists_on_duty", "neurologists_on_duty", "orthopaedic_specialists_on_duty",
    "trauma_specialists_on_duty", "emergency_doctors_on_duty", "nurses_on_duty",
    "emergency_teams_available", "resource_status", "data_source", "is_synthetic",
]
OPERATING_STATUSES = ["Operational", "Temporarily Limited", "Completely Unavailable"]
ALLOCATABLE_RESOURCE_COLUMNS = [
    "available_general_beds", "available_icu_beds", "available_emergency_beds",
    "available_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
    "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
    "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
]

# City-center coordinates are geographic anchors only; jittered locations and
# synthetic addresses do not identify real hospitals or exact premises.
INDIAN_CITIES = [
    ("Chennai", "Tamil Nadu", 13.0827, 80.2707), ("Bengaluru", "Karnataka", 12.9716, 77.5946),
    ("Hyderabad", "Telangana", 17.3850, 78.4867), ("Mumbai", "Maharashtra", 19.0760, 72.8777),
    ("New Delhi", "Delhi", 28.6139, 77.2090), ("Kolkata", "West Bengal", 22.5726, 88.3639),
    ("Pune", "Maharashtra", 18.5204, 73.8567), ("Ahmedabad", "Gujarat", 23.0225, 72.5714),
    ("Jaipur", "Rajasthan", 26.9124, 75.7873), ("Lucknow", "Uttar Pradesh", 26.8467, 80.9462),
    ("Kochi", "Kerala", 9.9312, 76.2673), ("Bhopal", "Madhya Pradesh", 23.2599, 77.4126),
    ("Guwahati", "Assam", 26.1445, 91.7362), ("Bhubaneswar", "Odisha", 20.2961, 85.8245),
    ("Nagpur", "Maharashtra", 21.1458, 79.0882), ("Chandigarh", "Chandigarh", 30.7333, 76.7794),
    ("Patna", "Bihar", 25.5941, 85.1376), ("Indore", "Madhya Pradesh", 22.7196, 75.8577),
    ("Surat", "Gujarat", 21.1702, 72.8311), ("Coimbatore", "Tamil Nadu", 11.0168, 76.9558),
]


def _hourly_profile(hour: int, weekend: bool) -> float:
    """Smooth stylized ED arrival rhythm with a weekend evening shift."""
    peak = 19 if weekend else 16
    circadian = 1.0 + 0.20 * np.cos(2 * np.pi * (hour - peak) / 24.0)
    early_morning_dip = 0.84 if 2 <= hour <= 5 else 1.0
    return float(circadian * early_morning_dip)


def generate_hospital_master(seed: int = SEED) -> pd.DataFrame:
    """Create 50 fictitious Indian hospital profiles and shared capacities."""
    rng = np.random.default_rng(seed)
    types = list(TYPE_CAPACITY)
    type_prob = [0.42, 0.38, 0.20]
    rows = []
    for i in range(N_HOSPITALS):
        hospital_id = f"H{i + 1:03d}"
        hospital_type = str(rng.choice(types, p=type_prob))
        gen_range, icu_range, *_ = TYPE_CAPACITY[hospital_type]
        general = int(rng.integers(gen_range[0], gen_range[1] + 1))
        icu = int(rng.integers(icu_range[0], icu_range[1] + 1))
        emergency = max(4, int(round((general + icu) * rng.uniform(0.06, 0.10))))
        ventilators = max(1, int(round(icu * rng.uniform(0.18, 0.32))))
        specialty_count = {
            "Community": int(rng.integers(0, 3)),
            "Regional": int(rng.integers(2, 5)),
            "Tertiary": int(rng.integers(4, 6)),
        }[hospital_type]
        chosen = set(rng.choice(OPTIONAL_SPECIALTIES, size=specialty_count, replace=False).tolist())
        specialties = {name: (name in chosen) for name in OPTIONAL_SPECIALTIES}
        specialties["offers_emergency_care"] = True
        if i in (16, 42):
            operating_status = "Completely Unavailable"
        elif i % 5 == 0:
            operating_status = "Temporarily Limited"
        else:
            operating_status = "Operational"
        city, state, city_lat, city_lon = INDIAN_CITIES[int(rng.integers(0, len(INDIAN_CITIES)))]
        latitude = float(np.clip(city_lat + rng.normal(0, 0.035), 6.0, 36.0))
        longitude = float(np.clip(city_lon + rng.normal(0, 0.045), 68.0, 98.0))
        area = str(rng.choice(["Central Zone", "North Sector", "Civic District", "East Ward", "South Block"]))
        total = general + icu + emergency
        rows.append({
            "hospital_id": hospital_id,
            "hospital_name": f"MediFlow {hospital_type} Hospital {hospital_id}",
            "hospital_type": hospital_type, **specialties, "city": city, "state": state,
            "latitude": round(latitude, 6), "longitude": round(longitude, 6),
            "address": f"Synthetic Plot {int(rng.integers(1, 250))}, {area}, {city}, {state}, India",
            "total_bed_capacity": total, "general_bed_capacity": general,
            "icu_bed_capacity": icu, "emergency_bed_capacity": emergency,
            "ventilator_capacity": ventilators,
            "hospital_contact": f"contact-{hospital_id.lower()}@synthetic.invalid",
            "operating_status": operating_status,
            "is_synthetic": True,
        })
    return pd.DataFrame(rows, columns=HOSPITAL_MASTER_COLUMNS)


def generate_resource_availability(hospital_master: pd.DataFrame, beds: pd.DataFrame,
                                   seed: int = SEED + 10000) -> pd.DataFrame:
    """Simulate hourly resource state; this is not confirmed live availability."""
    rng = np.random.default_rng(seed)
    rows: List[dict] = []
    bed_lookup = beds.sort_values(["hospital_id", "timestamp"])
    for profile in hospital_master.itertuples(index=False):
        group = bed_lookup.loc[bed_lookup.hospital_id == profile.hospital_id].reset_index(drop=True)
        hours = group.timestamp.dt.hour.to_numpy()
        weekends = group.timestamp.dt.dayofweek.to_numpy() >= 5
        shift_factor = np.where((hours >= 8) & (hours <= 17), 1.0,
                                np.where((hours >= 18) & (hours <= 22), 0.78, 0.55))
        shift_factor *= np.where(weekends, 0.90, 1.0)
        operating_status = profile.operating_status

        def staff_on_duty(max_count: int, offered: bool = True) -> np.ndarray:
            if not offered:
                return np.zeros(len(group), dtype=np.int64)
            return rng.binomial(max_count, np.clip(shift_factor, 0.05, 1.0)).astype(np.int64)

        cardiologists = staff_on_duty(max(1, int(np.ceil(profile.icu_bed_capacity / 18))), profile.offers_cardiology)
        neurologists = staff_on_duty(max(1, int(np.ceil(profile.icu_bed_capacity / 24))), profile.offers_neurology)
        orthopaedic = staff_on_duty(max(1, int(np.ceil(profile.emergency_bed_capacity / 9))), profile.offers_orthopaedics)
        trauma = staff_on_duty(max(1, int(np.ceil(profile.emergency_bed_capacity / 11))), profile.offers_trauma_care)
        emergency_doctors = staff_on_duty(max(2, int(np.ceil(profile.emergency_bed_capacity / 3))), profile.offers_emergency_care)
        nurses = staff_on_duty(max(5, int(np.ceil(profile.total_bed_capacity * 0.055))))
        max_teams = max(1, int(np.ceil(profile.emergency_bed_capacity / 5)))
        teams = np.minimum(staff_on_duty(max_teams, profile.offers_emergency_care), emergency_doctors // 2)

        vent_total = int(profile.ventilator_capacity)
        icu_util = (group.occupied_icu_beds.to_numpy(dtype=float)
                    / np.maximum(group.operational_icu_beds.to_numpy(dtype=float), 1.0))
        vent_used = rng.binomial(vent_total, np.clip(0.08 + 0.65 * icu_util, 0.05, 0.95))
        vent_available = (vent_total - vent_used if profile.offers_critical_care
                          else np.zeros(len(group), dtype=np.int64))
        # Rare simulated maintenance interruptions deliberately create zero availability.
        vent_outage = rng.random(len(group)) < 0.0008
        vent_available[vent_outage] = 0

        emergency_capacity = int(profile.emergency_bed_capacity)
        ed_census = group.emergency_ward_occupancy.to_numpy(dtype=np.int64)
        emergency_available = np.maximum(0, emergency_capacity - np.minimum(ed_census, emergency_capacity))
        available_general = group.available_general_beds.to_numpy(dtype=np.int64).copy()
        available_icu = group.available_icu_beds.to_numpy(dtype=np.int64).copy()

        # Operating status directly constrains all allocatable resources.
        if operating_status == "Temporarily Limited":
            available_general = np.floor(available_general * 0.50).astype(np.int64)
            available_icu = np.floor(available_icu * 0.50).astype(np.int64)
            emergency_available = np.floor(emergency_available * 0.50).astype(np.int64)
            vent_available = np.floor(vent_available * 0.50).astype(np.int64)
            cardiologists = np.floor(cardiologists * 0.50).astype(np.int64)
            neurologists = np.floor(neurologists * 0.50).astype(np.int64)
            orthopaedic = np.floor(orthopaedic * 0.50).astype(np.int64)
            trauma = np.floor(trauma * 0.50).astype(np.int64)
            emergency_doctors = np.floor(emergency_doctors * 0.50).astype(np.int64)
            nurses = np.floor(nurses * 0.50).astype(np.int64)
            teams = np.minimum(np.floor(teams * 0.50).astype(np.int64), emergency_doctors // 2)
        elif operating_status == "Completely Unavailable":
            available_general[:] = 0
            available_icu[:] = 0
            emergency_available[:] = 0
            vent_available[:] = 0
            cardiologists[:] = 0
            neurologists[:] = 0
            orthopaedic[:] = 0
            trauma[:] = 0
            emergency_doctors[:] = 0
            nurses[:] = 0
            teams[:] = 0

        core_zero = ((available_icu == 0) & (vent_available == 0)) | (
            (emergency_available == 0) & (emergency_doctors == 0))
        low_resource = ((available_general <= max(1, int(profile.general_bed_capacity * 0.05)))
                        | (available_icu == 0) | (emergency_available == 0)
                        | (vent_available == 0) | (emergency_doctors == 0))
        status = np.where(core_zero, "Critical", np.where(low_resource, "Limited", "Available")).astype(object)
        if operating_status == "Completely Unavailable":
            status[:] = "Unavailable"

        for i, timestamp in enumerate(group.timestamp):
            rows.append({
                "timestamp": timestamp, "hospital_id": profile.hospital_id,
                "operational_status": operating_status,
                "available_general_beds": int(available_general[i]),
                "available_icu_beds": int(available_icu[i]),
                "available_emergency_beds": int(emergency_available[i]),
                "available_ventilators": int(vent_available[i]), "total_ventilators": vent_total,
                "cardiologists_on_duty": int(cardiologists[i]),
                "neurologists_on_duty": int(neurologists[i]),
                "orthopaedic_specialists_on_duty": int(orthopaedic[i]),
                "trauma_specialists_on_duty": int(trauma[i]),
                "emergency_doctors_on_duty": int(emergency_doctors[i]),
                "nurses_on_duty": int(nurses[i]), "emergency_teams_available": int(teams[i]),
                "resource_status": str(status[i]), "data_source": "synthetic_simulator",
                "is_synthetic": True,
            })
    return (pd.DataFrame(rows, columns=RESOURCE_COLUMNS)
            .sort_values(["hospital_id", "timestamp"]).reset_index(drop=True))


def validate_hospital_master(master: pd.DataFrame) -> None:
    if list(master.columns) != HOSPITAL_MASTER_COLUMNS:
        raise ValueError("Hospital master schema mismatch")
    if master.isna().any().any():
        raise ValueError("Missing values in hospital master")
    if master.hospital_id.duplicated().any() or master.hospital_id.nunique() != N_HOSPITALS:
        raise ValueError("Hospital IDs must be unique and contain exactly 50 hospitals")
    if set(master.hospital_id) != {f"H{i:03d}" for i in range(1, N_HOSPITALS + 1)}:
        raise ValueError("Hospital master IDs do not match expected synthetic IDs")
    if not master.hospital_type.isin(TYPE_CAPACITY).all():
        raise ValueError("Unknown hospital_type")
    if not master.is_synthetic.eq(True).all():
        raise ValueError("Hospital master contains records not labeled synthetic")
    if not all(pd.api.types.is_bool_dtype(master[c]) for c in SPECIALTY_COLUMNS):
        raise ValueError("Specialization columns must be Boolean")
    if not master.offers_emergency_care.all():
        raise ValueError("Every hospital must offer emergency care")
    specialty_count = master[SPECIALTY_COLUMNS].sum(axis=1)
    type_ranges = {"Community": (1, 3), "Regional": (3, 5), "Tertiary": (5, 6)}
    for hospital_type, (minimum, maximum) in type_ranges.items():
        counts = specialty_count[master.hospital_type == hospital_type]
        if ((counts < minimum) | (counts > maximum)).any():
            raise ValueError(f"Specialty count violates {hospital_type} scope")
    if not master.operating_status.isin(OPERATING_STATUSES).all():
        raise ValueError("Invalid operating_status")
    capacity_cols = ["total_bed_capacity", "general_bed_capacity", "icu_bed_capacity",
                     "emergency_bed_capacity", "ventilator_capacity"]
    if (master[capacity_cols] < 0).any().any():
        raise ValueError("Negative hospital capacity")
    service_total = master.general_bed_capacity + master.icu_bed_capacity + master.emergency_bed_capacity
    if not (service_total <= master.total_bed_capacity).all():
        raise ValueError("Service capacities exceed total_bed_capacity")
    if not (master.ventilator_capacity <= master.icu_bed_capacity).all():
        raise ValueError("Ventilator capacity exceeds ICU capacity")
    if not master.latitude.between(6.0, 36.0).all() or not master.longitude.between(68.0, 98.0).all():
        raise ValueError("Coordinates outside the configured plausible India bounds")
    if not master.hospital_contact.str.endswith("@synthetic.invalid").all():
        raise ValueError("Hospital contact must use the reserved synthetic.invalid domain")


def validate_resource_availability(master: pd.DataFrame, beds: pd.DataFrame,
                                   demand: pd.DataFrame, resources: pd.DataFrame) -> None:
    if list(resources.columns) != RESOURCE_COLUMNS:
        raise ValueError("Resource availability schema mismatch")
    if resources.isna().any().any():
        raise ValueError("Missing values in resource availability")
    if resources.duplicated(["hospital_id", "timestamp"]).any():
        raise ValueError("Duplicate hospital_id + timestamp in resource availability")
    expected_ids = set(master.hospital_id)
    if (set(resources.hospital_id) != expected_ids or set(beds.hospital_id) != expected_ids
            or set(demand.hospital_id) != expected_ids):
        raise ValueError("Hospital IDs differ across master and hourly datasets")
    if not resources.is_synthetic.eq(True).all():
        raise ValueError("Resource records are not all labeled synthetic")
    if (resources.data_source != "synthetic_simulator").any():
        raise ValueError("Unexpected resource data_source")
    numeric = ["available_general_beds", "available_icu_beds", "available_emergency_beds",
               "available_ventilators", "total_ventilators", "cardiologists_on_duty",
               "neurologists_on_duty", "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
               "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available"]
    if (resources[numeric] < 0).any().any():
        raise ValueError("Negative availability or staffing count")
    if not resources.operational_status.isin(OPERATING_STATUSES).all():
        raise ValueError("Invalid hourly operational_status")
    if not resources.resource_status.isin(["Available", "Limited", "Critical", "Unavailable"]).all():
        raise ValueError("Invalid resource_status")

    expected_times = pd.date_range(START_UTC, periods=N_DAYS * 24, freq="h", tz="UTC")
    master_index = master.set_index("hospital_id")
    bed_index = beds.set_index(["hospital_id", "timestamp"])
    specialty_staff = {
        "cardiologists_on_duty": "offers_cardiology",
        "neurologists_on_duty": "offers_neurology",
        "orthopaedic_specialists_on_duty": "offers_orthopaedics",
        "trauma_specialists_on_duty": "offers_trauma_care",
        "emergency_doctors_on_duty": "offers_emergency_care",
        "emergency_teams_available": "offers_emergency_care",
    }
    allocatable = ALLOCATABLE_RESOURCE_COLUMNS
    for hospital_id, group in resources.groupby("hospital_id", sort=False):
        if not pd.DatetimeIndex(group.timestamp).equals(expected_times):
            raise ValueError(f"Invalid or incomplete hourly timestamps for {hospital_id}")
        profile = master_index.loc[hospital_id]
        if not group.operational_status.eq(profile.operating_status).all():
            raise ValueError(f"Hourly operational_status disagrees with master for {hospital_id}")
        for resource_col, spec_col in specialty_staff.items():
            if not bool(profile[spec_col]) and group[resource_col].ne(0).any():
                raise ValueError(f"{resource_col} must be zero when {spec_col} is false for {hospital_id}")
        if not bool(profile.offers_critical_care) and group.available_ventilators.ne(0).any():
            raise ValueError(f"Ventilators cannot be allocatable without critical care for {hospital_id}")
        if (group.available_general_beds > int(profile.general_bed_capacity)).any():
            raise ValueError(f"Available general beds exceed capacity for {hospital_id}")
        if (group.available_icu_beds > int(profile.icu_bed_capacity)).any():
            raise ValueError(f"Available ICU beds exceed capacity for {hospital_id}")
        if (group.available_emergency_beds > int(profile.emergency_bed_capacity)).any():
            raise ValueError(f"Available emergency beds exceed capacity for {hospital_id}")
        if (group.total_ventilators != int(profile.ventilator_capacity)).any():
            raise ValueError(f"Ventilator total inconsistent with master for {hospital_id}")
        if (group.available_ventilators > group.total_ventilators).any():
            raise ValueError(f"Available ventilators exceed total for {hospital_id}")
        if (group.emergency_teams_available > group.emergency_doctors_on_duty // 2).any():
            raise ValueError(f"Emergency teams exceed staffing support for {hospital_id}")
        bed_rows = bed_index.loc[hospital_id]
        if profile.operating_status == "Operational":
            if not np.array_equal(group.available_general_beds.to_numpy(), bed_rows.available_general_beds.to_numpy()):
                raise ValueError(f"Operational general-bed availability differs from occupancy data for {hospital_id}")
            if not np.array_equal(group.available_icu_beds.to_numpy(), bed_rows.available_icu_beds.to_numpy()):
                raise ValueError(f"Operational ICU availability differs from occupancy data for {hospital_id}")
        elif profile.operating_status == "Temporarily Limited":
            general_occupancy_availability = bed_rows.available_general_beds.to_numpy(dtype=float)
            icu_occupancy_availability = bed_rows.available_icu_beds.to_numpy(dtype=float)
            if ((group.available_general_beds.to_numpy(dtype=float) > general_occupancy_availability * 0.5).any()
                    or (group.available_general_beds > int(profile.general_bed_capacity * 0.5)).any()):
                raise ValueError(f"Limited general dispatchable beds exceed 50% of occupancy availability for {hospital_id}")
            if ((group.available_icu_beds.to_numpy(dtype=float) > icu_occupancy_availability * 0.5).any()
                    or (group.available_icu_beds > int(profile.icu_bed_capacity * 0.5)).any()):
                raise ValueError(f"Limited ICU dispatchable beds exceed 50% of occupancy availability for {hospital_id}")
            if (group.available_emergency_beds > int(profile.emergency_bed_capacity * 0.5)).any():
                raise ValueError(f"Limited emergency capacity is not restricted for {hospital_id}")
            staff_max = {
                "cardiologists_on_duty": max(1, int(np.ceil(profile.icu_bed_capacity / 18))),
                "neurologists_on_duty": max(1, int(np.ceil(profile.icu_bed_capacity / 24))),
                "orthopaedic_specialists_on_duty": max(1, int(np.ceil(profile.emergency_bed_capacity / 9))),
                "trauma_specialists_on_duty": max(1, int(np.ceil(profile.emergency_bed_capacity / 11))),
                "emergency_doctors_on_duty": max(2, int(np.ceil(profile.emergency_bed_capacity / 3))),
                "nurses_on_duty": max(5, int(np.ceil(profile.total_bed_capacity * 0.055))),
                "emergency_teams_available": max(1, int(np.ceil(profile.emergency_bed_capacity / 5))),
            }
            for column, maximum in staff_max.items():
                if (group[column] > int(maximum * 0.5)).any():
                    raise ValueError(f"Limited staffing exceeds restricted level for {hospital_id}: {column}")
            if (group.available_ventilators > (group.total_ventilators * 0.5)).any():
                raise ValueError(f"Limited ventilator availability exceeds restricted level for {hospital_id}")
        else:
            if group[allocatable].to_numpy().any():
                raise ValueError(f"Completely unavailable hospital has allocatable resources: {hospital_id}")
            if not group.resource_status.eq("Unavailable").all():
                raise ValueError(f"Unavailable hospital must have resource_status=Unavailable: {hospital_id}")

    if not resources[["hospital_id", "timestamp"]].reset_index(drop=True).equals(
            beds[["hospital_id", "timestamp"]].reset_index(drop=True)):
        raise ValueError("Resource timestamps do not match occupancy dataset")
    if not resources[["hospital_id", "timestamp"]].reset_index(drop=True).equals(
            demand[["hospital_id", "timestamp"]].reset_index(drop=True)):
        raise ValueError("Resource timestamps do not match demand dataset")


def validate_all_data(master: pd.DataFrame, beds: pd.DataFrame, demand: pd.DataFrame,
                      resources: pd.DataFrame) -> Dict[str, object]:
    validate_hospital_master(master)
    validate_data(beds, demand)
    validate_resource_availability(master, beds, demand, resources)
    master_index = master.set_index("hospital_id")
    for hospital_id, group in beds.groupby("hospital_id", sort=False):
        profile = master_index.loc[hospital_id]
        if not group.hospital_type.eq(profile.hospital_type).all():
            raise ValueError(f"Hospital type differs between master and bed dataset for {hospital_id}")
        if not group.total_general_beds.eq(profile.general_bed_capacity).all():
            raise ValueError(f"General bed capacity differs from master for {hospital_id}")
        if not group.total_icu_beds.eq(profile.icu_bed_capacity).all():
            raise ValueError(f"ICU capacity differs from master for {hospital_id}")
    checks = [
        "Required schemas and mandatory fields present; no missing values",
        "Unique hospital IDs and no duplicate hospital/timestamp keys",
        "Six Boolean specialization columns; emergency care for every hospital",
        "Community, Regional, and Tertiary specialty scope rules pass",
        "Master type and general/ICU capacities match hourly occupancy data",
        "Specialist duty counts are zero when the corresponding service is not offered",
        "Hourly operational_status matches the hospital master",
        "Operational general/ICU dispatchable beds equal occupancy availability",
        "Temporarily limited general/ICU beds are at most 50% of occupancy availability",
        "Temporarily limited equipment and staffing are restricted",
        "Completely unavailable hospitals have zero allocatable resources",
        "Nonnegative resource values and availability never exceeds physical capacity",
        "Hourly coverage, timestamps, and hospital IDs match all four datasets",
        "Every generated dataset row is explicitly labeled synthetic",
    ]
    status_counts = {str(k): int(v) for k, v in master.operating_status.value_counts().items()}
    specialty_counts = {column: int(master[column].sum()) for column in SPECIALTY_COLUMNS}
    return {
        "overall_status": "PASS",
        "synthetic_only": True,
        "seed": SEED,
        "period_start_utc": str(START_UTC),
        "period_end_utc_inclusive": str(START_UTC + pd.Timedelta(hours=N_DAYS * 24 - 1)),
        "period_hours_per_hospital": N_DAYS * 24,
        "hospital_count": int(master.hospital_id.nunique()),
        "operating_status_counts": status_counts,
        "specialty_hospital_counts": specialty_counts,
        "dataset_rows": {
            "synthetic_hospital_master.csv": int(len(master)),
            "synthetic_bed_occupancy.csv": int(len(beds)),
            "synthetic_emergency_demand.csv": int(len(demand)),
            "synthetic_hospital_resource_availability.csv": int(len(resources)),
        },
        "checks": [{"name": name, "status": "PASS"} for name in checks],
        "errors": [],
    }


def generate_data(seed: int = SEED, hospital_master: pd.DataFrame | None = None) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if hospital_master is None:
        hospital_master = generate_hospital_master(seed)
    rng = np.random.default_rng(seed)
    kept_hours = N_DAYS * 24
    total_hours = WARMUP_HOURS + kept_hours
    full_times = pd.date_range(
        START_UTC - pd.Timedelta(hours=WARMUP_HOURS), periods=total_hours,
        freq="h", tz="UTC"
    )
    day_of_week = full_times.dayofweek.to_numpy()
    hour_of_day = full_times.hour.to_numpy()
    is_weekend = (day_of_week >= 5)

    # A shared, persistent shock introduces occasional correlated surges across
    # multiple hospitals. Hospital-specific shocks add further heterogeneity.
    common_surge = np.zeros(total_hours, dtype=float)
    level = 0.0
    for t in range(total_hours):
        if level <= 0.02 and rng.random() < 0.0025:
            level = float(rng.uniform(0.45, 1.05))
        common_surge[t] = level
        level *= 0.78
        if level < 0.025:
            level = 0.0

    bed_rows: List[dict] = []
    demand_rows: List[dict] = []
    for h in range(N_HOSPITALS):
        profile = hospital_master.iloc[h]
        hospital_id = str(profile.hospital_id)
        hospital_type = str(profile.hospital_type)
        _, _, gen_util_rng, icu_util_rng, arrival_rng = TYPE_CAPACITY[hospital_type]
        total_gen = int(profile.general_bed_capacity)
        total_icu = int(profile.icu_bed_capacity)

        # Static blocked-bed counts represent beds unavailable for maintenance or
        # staffing in this stylized 180-day scenario. Operational = total - blocked.
        blocked_gen = int(round(total_gen * rng.uniform(0.01, 0.045)))
        blocked_icu = int(round(total_icu * rng.uniform(0.02, 0.08)))
        op_gen, op_icu = total_gen - blocked_gen, total_icu - blocked_icu
        reserved_gen = int(round(op_gen * rng.uniform(0.01, 0.04)))
        reserved_icu = int(round(op_icu * rng.uniform(0.02, 0.06)))
        max_gen_occ, max_icu_occ = op_gen - reserved_gen, op_icu - reserved_icu
        reserved_total = reserved_gen + reserved_icu
        blocked_total = blocked_gen + blocked_icu

        base_gen_util = float(rng.uniform(*gen_util_rng))
        base_icu_util = float(rng.uniform(*icu_util_rng))
        base_arrival_rate = float(rng.uniform(*arrival_rng)) * float(rng.lognormal(0.0, 0.16))
        local_surge = np.zeros(total_hours, dtype=float)
        local_level = 0.0
        for t in range(total_hours):
            if local_level <= 0.02 and rng.random() < 0.0018:
                local_level = float(rng.uniform(0.35, 0.95))
            local_surge[t] = local_level
            local_level *= 0.72
            if local_level < 0.025:
                local_level = 0.0

        arrivals = np.zeros(total_hours, dtype=np.int64)
        case_counts = np.zeros((total_hours, 5), dtype=np.int64)
        gen_occupied = np.zeros(total_hours, dtype=np.int64)
        icu_occupied = np.zeros(total_hours, dtype=np.int64)
        ed_census = np.zeros(total_hours, dtype=np.int64)
        gen_util = float(np.clip(base_gen_util + rng.normal(0, 0.012), 0.05, 0.95))
        icu_util = float(np.clip(base_icu_util + rng.normal(0, 0.012), 0.05, 0.95))
        local_profile_scale = float(rng.lognormal(0.0, 0.12))

        for t in range(total_hours):
            weekend = bool(is_weekend[t])
            dow_factor = 1.10 if weekend else (1.0 + (0.025 if day_of_week[t] in (0, 4) else 0.0))
            seasonal_factor = 1.0 + 0.07 * np.sin(2 * np.pi * (t / 24.0) / 90.0)
            surge_factor = 1.0 + common_surge[t] + local_surge[t]
            expected_arrivals = max(
                0.05,
                base_arrival_rate * local_profile_scale * _hourly_profile(int(hour_of_day[t]), weekend)
                * dow_factor * seasonal_factor * surge_factor,
            )
            arrivals[t] = int(rng.poisson(expected_arrivals))

            # Categories are mutually exclusive and exhaustive; probabilities are
            # fixed within a hospital scenario and counts always sum to arrivals.
            probs = np.array([0.16, 0.21, 0.19, 0.11, 0.33], dtype=float)
            if 18 <= hour_of_day[t] <= 23:
                probs += np.array([0.00, 0.035, 0.015, 0.00, -0.05])
            probs = probs / probs.sum()
            case_counts[t] = rng.multinomial(int(arrivals[t]), probs)

            demand_pressure = float(np.clip(arrivals[t] / max(expected_arrivals, 0.1) - 1.0, -1.0, 3.0))
            daily_gen_effect = 0.012 * np.cos(2 * np.pi * (hour_of_day[t] - 15) / 24.0)
            daily_icu_effect = 0.008 * np.cos(2 * np.pi * (hour_of_day[t] - 17) / 24.0)
            weekend_gen_effect = 0.012 if weekend else 0.0
            weekend_icu_effect = 0.008 if weekend else 0.0
            gen_target = np.clip(base_gen_util + daily_gen_effect + weekend_gen_effect + 0.010 * demand_pressure, 0.10, 0.97)
            icu_target = np.clip(base_icu_util + daily_icu_effect + weekend_icu_effect + 0.008 * demand_pressure, 0.08, 0.96)
            gen_util = float(np.clip(0.965 * gen_util + 0.035 * gen_target + rng.normal(0, 0.0045), 0.02, 0.999))
            icu_util = float(np.clip(0.970 * icu_util + 0.030 * icu_target + rng.normal(0, 0.0035), 0.02, 0.999))
            gen_occupied[t] = int(np.clip(round(gen_util * op_gen), 0, max_gen_occ))
            icu_occupied[t] = int(np.clip(round(icu_util * op_icu), 0, max_icu_occ))

            # A proxy concurrent ED census, not a licensed-bed count: arrivals in
            # the current and five prior hours with a stylized hourly retention of .68.
            ed_census[t] = int(round(sum(float(arrivals[t - k]) * (0.68 ** k) for k in range(6) if t - k >= 0)))

        prev1 = np.zeros(total_hours, dtype=np.int64)
        prev1[1:] = arrivals[:-1]
        prev3 = pd.Series(arrivals).shift(1).rolling(3, min_periods=3).sum().fillna(0).to_numpy(dtype=np.int64)
        prev24 = pd.Series(arrivals).shift(1).rolling(24, min_periods=24).sum().fillna(0).to_numpy(dtype=np.int64)

        for t in range(WARMUP_HOURS, total_hours):
            timestamp = full_times[t]
            occ_gen = int(gen_occupied[t])
            occ_icu = int(icu_occupied[t])
            avail_gen = op_gen - occ_gen - reserved_gen
            avail_icu = op_icu - occ_icu - reserved_icu
            bed_rows.append({
                "hospital_id": hospital_id, "timestamp": timestamp, "hospital_type": hospital_type,
                "total_general_beds": total_gen, "operational_general_beds": op_gen,
                "occupied_general_beds": occ_gen, "available_general_beds": avail_gen,
                "total_icu_beds": total_icu, "operational_icu_beds": op_icu,
                "occupied_icu_beds": occ_icu, "available_icu_beds": avail_icu,
                "reserved_beds": reserved_total, "blocked_beds": blocked_total,
                "emergency_ward_occupancy": int(ed_census[t]),
                "day_of_week": int(day_of_week[t]), "hour": int(hour_of_day[t]),
                "is_weekend": bool(is_weekend[t]), "is_synthetic": True,
            })
            demand_rows.append({
                "hospital_id": hospital_id, "timestamp": timestamp,
                "emergency_arrivals": int(arrivals[t]), "cardiac_cases": int(case_counts[t, 0]),
                "trauma_cases": int(case_counts[t, 1]), "respiratory_cases": int(case_counts[t, 2]),
                "neurological_cases": int(case_counts[t, 3]), "other_emergency_cases": int(case_counts[t, 4]),
                "previous_hour_arrivals": int(prev1[t]), "previous_3_hour_arrivals": int(prev3[t]),
                "previous_24_hour_arrivals": int(prev24[t]),
                "day_of_week": int(day_of_week[t]), "hour": int(hour_of_day[t]),
                "is_weekend": bool(is_weekend[t]), "is_synthetic": True,
            })

    beds = pd.DataFrame(bed_rows, columns=BED_COLUMNS).sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)
    demand = pd.DataFrame(demand_rows, columns=DEMAND_COLUMNS).sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)
    return beds, demand


def validate_data(beds: pd.DataFrame, demand: pd.DataFrame) -> None:
    """Fail fast on schema, coverage, temporal, case-mix, and resource errors."""
    assert list(beds.columns) == BED_COLUMNS, "Bed dataset schema mismatch"
    assert list(demand.columns) == DEMAND_COLUMNS, "Demand dataset schema mismatch"
    assert not beds.isna().any().any(), "Missing value in bed dataset"
    assert not demand.isna().any().any(), "Missing value in demand dataset"
    assert beds["is_synthetic"].eq(True).all() and demand["is_synthetic"].eq(True).all()
    assert not beds.duplicated(["hospital_id", "timestamp"]).any()
    assert not demand.duplicated(["hospital_id", "timestamp"]).any()
    assert set(beds.hospital_id) == set(demand.hospital_id)
    assert beds[["hospital_id", "timestamp"]].equals(demand[["hospital_id", "timestamp"]])

    expected = pd.date_range(START_UTC, periods=N_DAYS * 24, freq="h", tz="UTC")
    for frame in (beds, demand):
        assert frame.hospital_id.nunique() == N_HOSPITALS
        for _, group in frame.groupby("hospital_id", sort=False):
            actual = pd.DatetimeIndex(group.timestamp)
            assert len(group) == len(expected) and actual.equals(expected), "Incomplete/non-hourly hospital series"
            assert group.timestamp.is_monotonic_increasing
            assert (group.day_of_week.to_numpy() == group.timestamp.dt.dayofweek.to_numpy()).all()
            assert (group.hour.to_numpy() == group.timestamp.dt.hour.to_numpy()).all()
            assert (group.is_weekend.to_numpy() == (group.timestamp.dt.dayofweek.to_numpy() >= 5)).all()

    bed_nonnegative = [c for c in BED_COLUMNS if c.endswith("_beds") or c == "emergency_ward_occupancy"]
    assert (beds[bed_nonnegative] >= 0).all().all()
    assert (beds.occupied_general_beds <= beds.operational_general_beds).all()
    assert (beds.occupied_icu_beds <= beds.operational_icu_beds).all()
    assert (beds.operational_general_beds <= beds.total_general_beds).all()
    assert (beds.operational_icu_beds <= beds.total_icu_beds).all()
    assert (beds.total_general_beds + beds.total_icu_beds
            - beds.operational_general_beds - beds.operational_icu_beds == beds.blocked_beds).all()
    assert (beds.reserved_beds <= beds.operational_general_beds + beds.operational_icu_beds
            - beds.occupied_general_beds - beds.occupied_icu_beds).all()
    assert (beds.available_general_beds + beds.available_icu_beds
            == beds.operational_general_beds + beds.operational_icu_beds
            - beds.occupied_general_beds - beds.occupied_icu_beds - beds.reserved_beds).all()
    assert (beds.available_general_beds >= 0).all() and (beds.available_icu_beds >= 0).all()

    arrival_cols = ["emergency_arrivals", "cardiac_cases", "trauma_cases", "respiratory_cases",
                    "neurological_cases", "other_emergency_cases", "previous_hour_arrivals",
                    "previous_3_hour_arrivals", "previous_24_hour_arrivals"]
    assert (demand[arrival_cols] >= 0).all().all()
    case_cols = ["cardiac_cases", "trauma_cases", "respiratory_cases", "neurological_cases", "other_emergency_cases"]
    assert (demand[case_cols].sum(axis=1) == demand.emergency_arrivals).all()
    for _, group in demand.groupby("hospital_id", sort=False):
        g = group.reset_index(drop=True)
        assert np.array_equal(g.previous_hour_arrivals.to_numpy()[1:], g.emergency_arrivals.to_numpy()[:-1])
        assert np.array_equal(g.previous_3_hour_arrivals.to_numpy()[3:],
                              np.array([g.emergency_arrivals.iloc[i-3:i].sum() for i in range(3, len(g))]))
        assert np.array_equal(g.previous_24_hour_arrivals.to_numpy()[24:],
                              np.array([g.emergency_arrivals.iloc[i-24:i].sum() for i in range(24, len(g))]))


def add_features_and_targets(beds: pd.DataFrame, demand: pd.DataFrame) -> pd.DataFrame:
    df = beds.merge(demand, on=["hospital_id", "timestamp", "day_of_week", "hour", "is_weekend", "is_synthetic"],
                    how="inner", validate="one_to_one", suffixes=("", "_demand"))
    df = df.sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)
    # Calendar fields are re-derived from the UTC timestamp at each forecast origin.
    df["hour"] = df.timestamp.dt.hour.astype(int)
    df["day_of_week"] = df.timestamp.dt.dayofweek.astype(int)
    df["is_weekend"] = (df.day_of_week >= 5).astype(int)
    group = df.groupby("hospital_id", sort=False)

    for col, prefix in [("occupied_general_beds", "gen"), ("occupied_icu_beds", "icu")]:
        df[f"{prefix}_occ_current"] = df[col]
        for lag in (1, 3, 24):
            df[f"{prefix}_occ_lag{lag}"] = group[col].shift(lag)
        # Current observation is complete at cutoff: rolling windows include t.
        df[f"{prefix}_occ_roll6_including_t"] = group[col].transform(lambda s: s.rolling(6, min_periods=6).mean())
        df[f"{prefix}_occ_roll24_including_t"] = group[col].transform(lambda s: s.rolling(24, min_periods=24).mean())

    # Occupancy targets at t+3; demand target excludes t and sums t+1, t+2, t+3.
    group = df.groupby("hospital_id", sort=False)
    df["target_general_beds_t_plus_3"] = group.occupied_general_beds.shift(-3)
    df["target_icu_beds_t_plus_3"] = group.occupied_icu_beds.shift(-3)
    demand_group = df.groupby("hospital_id", sort=False).emergency_arrivals
    df["target_emergency_next_3h"] = sum(demand_group.shift(-k) for k in (1, 2, 3))
    return df


NUMERIC_FEATURES = [
    "total_general_beds", "operational_general_beds", "occupied_general_beds", "available_general_beds",
    "total_icu_beds", "operational_icu_beds", "occupied_icu_beds", "available_icu_beds",
    "reserved_beds", "blocked_beds", "emergency_ward_occupancy", "hour", "day_of_week", "is_weekend",
    "gen_occ_lag1", "gen_occ_lag3", "gen_occ_lag24", "gen_occ_roll6_including_t", "gen_occ_roll24_including_t",
    "icu_occ_lag1", "icu_occ_lag3", "icu_occ_lag24", "icu_occ_roll6_including_t", "icu_occ_roll24_including_t",
    "emergency_arrivals", "previous_hour_arrivals", "previous_3_hour_arrivals", "previous_24_hour_arrivals",
    "cardiac_cases", "trauma_cases", "respiratory_cases", "neurological_cases", "other_emergency_cases",
]
CATEGORICAL_FEATURES = ["hospital_id", "hospital_type"]
FEATURES = CATEGORICAL_FEATURES + NUMERIC_FEATURES


TUNING_GRID = [
    {"n_estimators": 250, "max_depth": 4, "learning_rate": 0.05,
     "subsample": 0.85, "colsample_bytree": 0.85, "reg_lambda": 1.0},
    {"n_estimators": 400, "max_depth": 4, "learning_rate": 0.03,
     "subsample": 0.90, "colsample_bytree": 0.90, "reg_lambda": 3.0},
    {"n_estimators": 250, "max_depth": 6, "learning_rate": 0.05,
     "subsample": 0.85, "colsample_bytree": 0.85, "reg_lambda": 3.0},
    {"n_estimators": 400, "max_depth": 6, "learning_rate": 0.03,
     "subsample": 0.90, "colsample_bytree": 0.90, "reg_lambda": 1.0},
]
TUNING_FOLD_START_DAYS = (90, 110, 130)
TUNING_VALIDATION_DAYS = 14


def make_pipeline(seed: int = SEED, params: Dict[str, object] | None = None) -> Pipeline:
    prep = ColumnTransformer(
        [("categorical", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL_FEATURES),
         ("numeric", "passthrough", NUMERIC_FEATURES)],
        remainder="drop",
    )
    model_params = {
        "objective": "reg:squarederror", "n_estimators": 300, "max_depth": 6,
        "learning_rate": 0.05, "subsample": 0.85, "colsample_bytree": 0.85,
        "reg_lambda": 1.0, "random_state": seed, "n_jobs": -1, "tree_method": "hist",
    }
    if params:
        model_params.update(params)
    reg = XGBRegressor(**model_params)
    return Pipeline([("preprocess", prep), ("model", reg)])


def temporal_tune(usable: pd.DataFrame, target_cols: List[str]) -> Tuple[Dict[str, dict], Dict[str, object]]:
    """Choose hyperparameters using expanding-window validation before final test.

    Each fold trains only on rows whose full t+3 target ends before the fold
    cutoff, then scores the next 14 days. The final 30-day test period is untouched.
    """
    target_end = usable.timestamp + pd.Timedelta(hours=3)
    folds = []
    for start_day in TUNING_FOLD_START_DAYS:
        start = START_UTC + pd.Timedelta(days=start_day)
        end = start + pd.Timedelta(days=TUNING_VALIDATION_DAYS)
        folds.append((start, end))

    chosen: Dict[str, dict] = {}
    report: Dict[str, object] = {
        "selection_metric": "mean absolute error pooled over three chronological validation windows",
        "folds": [{"validation_start_utc": str(a), "validation_end_exclusive_utc": str(b)} for a, b in folds],
        "grid": TUNING_GRID,
        "targets": {},
    }
    for target in target_cols:
        candidate_results = []
        for candidate_id, params in enumerate(TUNING_GRID, start=1):
            pooled_actual: List[np.ndarray] = []
            pooled_predicted: List[np.ndarray] = []
            fold_results = []
            for fold_start, fold_end in folds:
                train_mask = (usable.timestamp < fold_start) & (target_end < fold_start)
                valid_mask = ((usable.timestamp >= fold_start) & (usable.timestamp < fold_end)
                              & (target_end < fold_end))
                train_fold = usable.loc[train_mask]
                valid_fold = usable.loc[valid_mask]
                if train_fold.empty or valid_fold.empty:
                    raise RuntimeError(f"Empty tuning fold for {target} at {fold_start}")
                candidate = make_pipeline(params=params)
                candidate.fit(train_fold[FEATURES], train_fold[target].astype(float))
                actual = valid_fold[target].to_numpy(dtype=float)
                predicted = candidate.predict(valid_fold[FEATURES])
                pooled_actual.append(actual)
                pooled_predicted.append(predicted)
                fold_results.append({
                    "validation_start_utc": str(fold_start),
                    "train_rows": int(len(train_fold)), "validation_rows": int(len(valid_fold)),
                    "mae": float(mean_absolute_error(actual, predicted)),
                })
            pooled_mae = float(mean_absolute_error(np.concatenate(pooled_actual), np.concatenate(pooled_predicted)))
            candidate_results.append({"candidate_id": candidate_id, "params": params,
                                      "pooled_validation_mae": pooled_mae, "folds": fold_results})
        best = min(candidate_results, key=lambda item: item["pooled_validation_mae"])
        chosen[target] = dict(best["params"])
        report["targets"][target] = {"selected_candidate_id": best["candidate_id"],
                                     "selected_params": best["params"],
                                     "candidates": candidate_results}
    return chosen, report


def historical_demand_baseline(test: pd.DataFrame, demand: pd.DataFrame) -> np.ndarray:
    """Mean of same weekday/hour arrivals at each lead, from prior 4 weeks.

    For lead k in {1,2,3}, it averages arrivals at t+k-7d, ..., t+k-28d.
    Every lookup timestamp is no later than origin t, so it is available at cutoff.
    """
    series = demand.set_index(["hospital_id", "timestamp"])["emergency_arrivals"]
    result = np.zeros(len(test), dtype=float)
    for lead in (1, 2, 3):
        vals = []
        for week in range(1, 5):
            lookup_ts = test.timestamp + pd.Timedelta(hours=lead) - pd.Timedelta(days=7 * week)
            idx = pd.MultiIndex.from_arrays([test.hospital_id.to_numpy(), lookup_ts.to_numpy()])
            vals.append(series.reindex(idx).to_numpy(dtype=float))
        result += np.nanmean(np.vstack(vals), axis=0)
    return result


def score(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    return {"mae": float(mean_absolute_error(y_true, y_pred)),
            "rmse": float(np.sqrt(mean_squared_error(y_true, y_pred))),
            "r2": float(r2_score(y_true, y_pred))}


def train_and_export(beds: pd.DataFrame, demand: pd.DataFrame, output_dir: Path) -> Dict[str, object]:
    if _MODEL_IMPORT_ERROR is not None:
        raise RuntimeError("Model training requires scikit-learn, xgboost, and joblib; dataset-only mode does not") from _MODEL_IMPORT_ERROR
    models_dir = output_dir / "models"
    predictions_dir = output_dir / "predictions"
    reports_dir = output_dir / "reports"
    for folder in (models_dir, predictions_dir, reports_dir):
        folder.mkdir(parents=True, exist_ok=True)
    df = add_features_and_targets(beds, demand)
    cutoff = START_UTC + pd.Timedelta(days=N_DAYS - TEST_DAYS)
    last_observed = START_UTC + pd.Timedelta(hours=N_DAYS * 24 - 1)
    target_end = df.timestamp + pd.Timedelta(hours=3)
    target_cols = ["target_general_beds_t_plus_3", "target_icu_beds_t_plus_3", "target_emergency_next_3h"]
    usable = df.dropna(subset=FEATURES + target_cols).copy()
    # Use forecast-origin timestamps. Training targets must end strictly before
    # cutoff; test origin starts at cutoff, and all targets must fit in observed data.
    train = usable[(usable.timestamp < cutoff) & (target_end.loc[usable.index] < cutoff)].copy()
    test = usable[(usable.timestamp >= cutoff) & (target_end.loc[usable.index] <= last_observed)].copy()
    if train.empty or test.empty:
        raise RuntimeError("Chronological split produced an empty partition")
    if not (train.timestamp.max() < cutoff <= test.timestamp.min()):
        raise AssertionError("Chronological split boundary invalid")

    tasks = [
        ("general_beds", "target_general_beds_t_plus_3", "occupied_general_beds", "general_beds_predictions.csv"),
        ("icu_beds", "target_icu_beds_t_plus_3", "occupied_icu_beds", "icu_beds_predictions.csv"),
        ("emergency_demand", "target_emergency_next_3h", None, "emergency_demand_predictions.csv"),
    ]
    target_map = {name: target for name, target, _, _ in tasks}
    selected_params, tuning_report = temporal_tune(usable, list(target_map.values()))
    selected_by_name = {name: selected_params[target_map[name]] for name, *_ in tasks}
    metrics: Dict[str, object] = {
        "synthetic_only": True, "seed": SEED, "start_utc": str(START_UTC),
        "dataset_days": N_DAYS, "hospitals": N_HOSPITALS,
        "test_cutoff_utc": str(cutoff), "test_period_days": TEST_DAYS,
        "train_rows_per_target": int(len(train)), "test_rows_per_target": int(len(test)),
        "training_origin_max_utc": str(train.timestamp.max()), "testing_origin_min_utc": str(test.timestamp.min()),
        "feature_columns": FEATURES,
        "selected_xgboost_settings_by_target": selected_by_name,
        "tuning_method": "4-candidate grid, pooled MAE across expanding chronological validation windows at day 90, 110, and 130; each window is 14 days; final 30-day test is not used for selection",
        "tuning_results": tuning_report,
        "targets": {
            "general_beds": "occupied_general_beds at origin timestamp + 3 hours",
            "icu_beds": "occupied_icu_beds at origin timestamp + 3 hours",
            "emergency_demand": "sum of emergency_arrivals at origin + 1, + 2, + 3 hours; excludes current hour",
        },
        "evaluation_protocol": "Common timestamp cutoff across hospitals. Training rows whose t+3 target reaches cutoff are removed. Test features use only observed data available at each forecast origin; target horizon must fit in the dataset.",
    }
    for name, target_col, persist_col, pred_file in tasks:
        model = make_pipeline(params=selected_by_name[name])
        model.fit(train[FEATURES], train[target_col].astype(float))
        y_true = test[target_col].to_numpy(dtype=float)
        y_pred = model.predict(test[FEATURES])
        baseline = (test[persist_col].to_numpy(dtype=float) if persist_col
                    else historical_demand_baseline(test, demand))
        metrics[name] = {"model": score(y_true, y_pred), "baseline": score(y_true, baseline)}

        output = pd.DataFrame({
            "hospital_id": test.hospital_id.to_numpy(),
            "forecast_origin_timestamp_utc": test.timestamp.astype(str).to_numpy(),
            "target_start_timestamp_utc": (test.timestamp + pd.Timedelta(hours=1 if name == "emergency_demand" else 3)).astype(str).to_numpy(),
            "target_end_timestamp_utc": (test.timestamp + pd.Timedelta(hours=3)).astype(str).to_numpy(),
            "actual": y_true, "predicted": y_pred, "baseline_predicted": baseline,
            "is_synthetic": True,
        })
        output.to_csv(predictions_dir / pred_file, index=False)
        # Pipeline serialization retains preprocessing and the fitted regressor.
        joblib.dump({"pipeline": model, "features": FEATURES, "target": target_col,
                     "test_cutoff_utc": str(cutoff), "synthetic_only": True,
                     "selected_hyperparameters": selected_by_name[name]},
                    models_dir / f"{name}_xgboost_pipeline.joblib")
    return metrics


def write_readme(output_dir: Path, cutoff: pd.Timestamp, train_rows: int, test_rows: int) -> None:
    text = f'''# MediFlow synthetic forecasting run\n\nAll records are simulated and are not actual hospital or patient records. Metrics on these generated data do not establish real-world predictive accuracy or clinical suitability. Do not use these artifacts as the sole basis for clinical or emergency resource decisions.\n\n## Data and definitions\n- 50 synthetic IDs (H001-H050), hourly UTC, {N_DAYS} retained days from {START_UTC}. A 24-hour simulated warm-up is used before the retained start to populate demand lag fields; warm-up rows are not exported.\n- `is_synthetic=true` labels every exported data and prediction row.\n- `total_*_beds` is scenario physical capacity. `blocked_beds` is the aggregate number unavailable for maintenance/staffing; operational beds by service equal total less the corresponding internal blocked allocation. `reserved_beds` is the aggregate of unoccupied operational beds held for planned/committed use. `available_*_beds = operational_*_beds - occupied_*_beds - reserved_*_beds_by_service`. Reserved beds are split internally between general and ICU; exported `reserved_beds` is their sum. Occupancy is constrained to operational capacity minus reserved beds.\n- `emergency_ward_occupancy` is a stylized concurrent ED census proxy, calculated from current and prior five hourly arrivals with 0.68 hourly retention. It is not a bed count.\n- Emergency case categories are mutually exclusive and sum exactly to `emergency_arrivals`. Demand lags exclude the current hour: previous 3-hour = t-3..t-1; previous 24-hour = t-24..t-1.\n- Simulation uses type-specific capacities/utilization bands, hospital-specific parameters, hourly/weekday/weekend seasonality, autoregressive occupancy, and persistent shared/local demand shocks. These are transparent development assumptions, not claims of clinical realism.\n\n## Forecasting\n- Prediction cutoff is after the current hour's observation is complete. Occupancy features include current occupancy, prior 1/3/24-hour observations, and 6/24-hour rolling means including t. Emergency current-hour counts and lag aggregates are available at cutoff. Rolling/lag calculations are grouped by hospital.\n- Occupancy targets are observed general/ICU occupancy at t+3. Demand target sums arrivals at t+1 through t+3 (not t).\n- Common chronological test cutoff: {cutoff}. Train origins have targets strictly before cutoff; test origins are at/after cutoff. Test feature histories may use prior observed records, including earlier test-period observations, as would be available at each rolling forecast origin.\n- Train rows per target: {train_rows}; test rows per target: {test_rows}. Fit preprocessing (hospital/type one-hot encoding) and XGBoost on training data only. Select hyperparameters using a four-setting grid and expanding chronological validation windows starting on days 90, 110, and 130 (14 days each), before the final test cutoff. The selected settings and fold MAEs are saved in `tuning_results.json` and `metrics.json`. Baselines: occupancy persistence at t; demand mean of the matching weekday/hour for each lead, using the prior four weeks only.\n- For reload: `artifact = joblib.load('models/general_beds_xgboost_pipeline.joblib')`; predict with `artifact['pipeline'].predict(frame[artifact['features']])` after constructing the same cutoff-safe features.\n\n## CSV schemas\nBed occupancy columns (in order): {', '.join(BED_COLUMNS)}.\nEmergency demand columns (in order): {', '.join(DEMAND_COLUMNS)}. `timestamp` is UTC ISO-8601.\n\n## Output files\nSee the `datasets/`, `models/`, `predictions/`, and `reports/` tree appended below; the README is at the output root.\n\n## Reproducibility\nSeed: {SEED}. Install dependencies with `python -m pip install numpy pandas scikit-learn xgboost joblib`, then run `python mediflow_synthetic_pipeline.py --output-dir mediflow_synthetic_output`. Use time-based validation (prefer several rolling-origin cutoffs) rather than random splitting. Never compute a feature using target-period data or any observation after its forecast origin.\n'''
    (output_dir / "README.md").write_text(text, encoding="utf-8")


def append_extended_readme(output_dir: Path, master: pd.DataFrame, beds: pd.DataFrame,
                           demand: pd.DataFrame, resources: pd.DataFrame,
                           validation_summary: Dict[str, object], metrics: Dict[str, object]) -> None:
    model_lines = []
    for name, title, target in [
        ("general_beds", "General-bed occupancy", "occupied general beds at t+3 hours"),
        ("icu_beds", "ICU occupancy", "occupied ICU beds at t+3 hours"),
        ("emergency_demand", "Emergency demand", "arrivals summed over t+1 through t+3"),
    ]:
        result = metrics[name]
        model_lines.append(
            f"- {title}: target is {target}; held-out MAE={result['model']['mae']:.4f}, "
            f"RMSE={result['model']['rmse']:.4f}, R2={result['model']['r2']:.4f}; "
            f"baseline MAE={result['baseline']['mae']:.4f}."
        )
    section = f'''\n\n## Added hospital intelligence datasets\n- `datasets/synthetic_hospital_master.csv`: {len(master)} records; columns: {', '.join(master.columns)}. City centers are Indian geographic anchors with jitter; names, addresses, and contact emails are synthetic placeholders (the email domain is reserved `.invalid`). Service capacities sum to no more than total capacity.\n- `datasets/synthetic_hospital_resource_availability.csv`: {len(resources)} hourly records; columns: {', '.join(resources.columns)}. Simulated availability; this dataset is not confirmed real-time availability and must not be represented as such. Resource matching may use it only as synthetic scenario state. Staff counts vary with day/night/evening shifts and weekends; ventilator availability follows a simulated ICU load plus rare downtime. `resource_status` is Available, Limited, or Critical based on modeled low/zero resource thresholds.\n- `datasets/synthetic_bed_occupancy.csv`: {len(beds)} hourly records; columns: {', '.join(beds.columns)}.\n- `datasets/synthetic_emergency_demand.csv`: {len(demand)} hourly records; columns: {', '.join(demand.columns)}.\n\n## Model targets and held-out results\n{chr(10).join(model_lines)}\nThese scores are from this synthetic simulation only and do not demonstrate clinical suitability or real-world accuracy.\n\n## Validation summary\n```json\n{json.dumps(validation_summary, indent=2)}\n```\n\n## Output layout\n```text\ndatasets/\n  synthetic_hospital_master.csv\n  synthetic_bed_occupancy.csv\n  synthetic_emergency_demand.csv\n  synthetic_hospital_resource_availability.csv\nmodels/\n  general_beds_xgboost_pipeline.joblib\n  icu_beds_xgboost_pipeline.joblib\n  emergency_demand_xgboost_pipeline.joblib\npredictions/\n  general_beds_predictions.csv\n  icu_beds_predictions.csv\n  emergency_demand_predictions.csv\nreports/\n  metrics.json\n  tuning_results.json\nREADME.md\n```\n'''
    readme = output_dir / "README.md"
    with readme.open("a", encoding="utf-8") as handle:
        handle.write(section)


def create_dataset_summary(master: pd.DataFrame, beds: pd.DataFrame, demand: pd.DataFrame,
                           resources: pd.DataFrame) -> Dict[str, object]:
    datasets = {
        "synthetic_hospital_master.csv": master,
        "synthetic_bed_occupancy.csv": beds,
        "synthetic_emergency_demand.csv": demand,
        "synthetic_hospital_resource_availability.csv": resources,
    }
    return {
        "synthetic_only": True,
        "seed": SEED,
        "hospital_count": int(master.hospital_id.nunique()),
        "period_start_utc": str(START_UTC),
        "period_end_utc_inclusive": str(START_UTC + pd.Timedelta(hours=N_DAYS * 24 - 1)),
        "hours_per_hospital": N_DAYS * 24,
        "datasets": {
            name: {"records": int(len(frame)), "columns": list(frame.columns)}
            for name, frame in datasets.items()
        },
        "operating_status_counts": {str(k): int(v) for k, v in master.operating_status.value_counts().items()},
        "specialty_hospital_counts": {c: int(master[c].sum()) for c in SPECIALTY_COLUMNS},
    }


def write_phase1_readme(output_dir: Path, summary: Dict[str, object],
                        validation_report: Dict[str, object], dataset_only: bool,
                        metrics: Dict[str, object] | None = None) -> None:
    dataset_lines = []
    for name, info in summary["datasets"].items():
        dataset_lines.append(f"- `datasets/{name}` — {info['records']:,} rows; columns: {', '.join(info['columns'])}.")
    model_lines = [
        "- General-bed occupancy target: occupied general beds at t+3 hours.",
        "- ICU occupancy target: occupied ICU beds at t+3 hours.",
        "- Emergency-demand target: arrivals summed over t+1 through t+3.",
    ]
    if metrics is None:
        model_status = "Dataset-only mode: model training was not run. The existing model-training pipeline remains available in full mode."
    else:
        model_status = "\n".join(
            f"- {name}: MAE {metrics[name]['model']['mae']:.4f}, RMSE {metrics[name]['model']['rmse']:.4f}, "
            f"R2 {metrics[name]['model']['r2']:.4f}; baseline MAE {metrics[name]['baseline']['mae']:.4f}."
            for name in ("general_beds", "icu_beds", "emergency_demand")
        )
    training_section = "\n".join(model_lines) if metrics is None else model_status
    readme = f'''# MediFlow Phase 1 — synthetic dataset preparation\n\nAll records in this package are synthetic. They are not real hospital records, and do not establish clinical suitability or real-world model accuracy. Resource availability is simulated scenario state, not confirmed real-time availability.\n\n## Dataset summary\n- Hospitals: {summary['hospital_count']}; IDs remain H001–H050.\n- Period: {summary['period_start_utc']} through {summary['period_end_utc_inclusive']} UTC; {summary['hours_per_hospital']:,} hours per hospital.\n{chr(10).join(dataset_lines)}\n\n## Specialization rules\nEvery hospital offers emergency care. Community hospitals have emergency care plus 0–2 optional specialties; Regional hospitals have emergency care plus 2–4; Tertiary hospitals have emergency care plus 4–5. Unsupported specialists are zero on every hourly row.\n\n## Operating and resource rules\n`operating_status` is shared from the master to hourly resource rows. Operational hospitals use normal simulated availability. Temporarily Limited hospitals have each allocatable bed, equipment, and staffing count restricted to at most 50% of its normal simulated value/capacity. Completely Unavailable hospitals have zero allocatable beds, ventilators, on-duty staff, and emergency teams; `total_ventilators` remains a capacity field, not allocatable inventory. Resource status is Available/Limited/Critical/Unavailable. The `available_general_beds` and `available_icu_beds` columns in `synthetic_bed_occupancy.csv` mean simulated occupancy availability before extra dispatch restrictions. The same-named columns in `synthetic_hospital_resource_availability.csv` mean dispatchable availability after operating-status restrictions. Operational hospitals match the occupancy dataset exactly; Temporarily Limited hospitals are capped at 50% of the corresponding occupancy availability; Completely Unavailable hospitals have zero dispatchable beds. Example: 20 available general beds in occupancy can mean only 10 dispatchable general beds in the resource feed for a Temporarily Limited hospital. The same rule applies to ICU beds.\n\n## Validation\n`reports/validation_report.json` is written only after validation; a failed run writes an explicit FAIL report and exits nonzero. Checks cover schemas, mandatory values, synthetic labels, ID uniqueness and joins, complete hourly coverage, duplicate keys, capacity accounting, specialty scope, specialty-to-staff consistency, operating-status restrictions, Operational bed equality with occupancy, Temporarily Limited bed availability at no more than half of occupancy availability, zero allocation for Completely Unavailable hospitals, and nonnegative/within-physical-capacity resources.\n\nValidation result for this run: **{validation_report['overall_status']}**.\n\n## XGBoost training pipeline\n{training_section}\n{'' if metrics is None else 'Evaluation and baseline details are in `reports/metrics.json`; tuning comparisons are in `reports/tuning_results.json`. Scores are synthetic-only.'}\n\n## Run commands\nInstall dataset dependencies: `python -m pip install numpy pandas`. For full XGBoost training also install `scikit-learn xgboost joblib`.\n\nDataset-only Phase 1: `python "mediflow_synthetic_pipeline (4).py" --dataset-only --output-dir mediflow_phase1_output`\n\nFull existing pipeline: `python "mediflow_synthetic_pipeline (4).py" --output-dir mediflow_output`\n\nIn dataset-only mode, no models or prediction files are fitted or exported. Seed is {SEED}.\n'''
    (output_dir / "README.md").write_text(readme, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("mediflow_synthetic_output"))
    parser.add_argument("--dataset-only", action="store_true",
                        help="Generate and validate Phase 1 datasets without running XGBoost tuning/training")
    args = parser.parse_args()
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    datasets_dir = out / "datasets"
    reports_dir = out / "reports"
    datasets_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    validation_path = reports_dir / "validation_report.json"

    if not args.dataset_only and _MODEL_IMPORT_ERROR is not None:
        raise RuntimeError("Full mode requires scikit-learn, xgboost, and joblib. Use --dataset-only for Phase 1 only.") from _MODEL_IMPORT_ERROR

    try:
        master = generate_hospital_master(seed=SEED)
        beds, demand = generate_data(seed=SEED, hospital_master=master)
        resources = generate_resource_availability(master, beds, seed=SEED + 10000)
        validation_report = validate_all_data(master, beds, demand, resources)
    except Exception as exc:
        failure_report = {
            "overall_status": "FAIL", "synthetic_only": True, "seed": SEED,
            "errors": [f"{type(exc).__name__}: {exc}"],
        }
        validation_path.write_text(json.dumps(failure_report, indent=2), encoding="utf-8")
        print(json.dumps(failure_report, indent=2))
        raise

    # Write the PASS report only after every validation function returns successfully.
    validation_path.write_text(json.dumps(validation_report, indent=2), encoding="utf-8")
    master.to_csv(datasets_dir / "synthetic_hospital_master.csv", index=False)
    beds.to_csv(datasets_dir / "synthetic_bed_occupancy.csv", index=False)
    demand.to_csv(datasets_dir / "synthetic_emergency_demand.csv", index=False)
    resources.to_csv(datasets_dir / "synthetic_hospital_resource_availability.csv", index=False)

    dataset_summary = create_dataset_summary(master, beds, demand, resources)
    dataset_summary["validation_status"] = validation_report["overall_status"]
    dataset_summary["data_paths"] = {
        name: str((datasets_dir / name).resolve()) for name in dataset_summary["datasets"]
    }
    (reports_dir / "dataset_summary.json").write_text(json.dumps(dataset_summary, indent=2), encoding="utf-8")

    metrics = None
    if not args.dataset_only:
        metrics = train_and_export(beds, demand, out)
        metrics["dataset_row_counts"] = validation_report["dataset_rows"]
        metrics["data_paths"] = dataset_summary["data_paths"]
        metrics["validation_report_path"] = str(validation_path.resolve())
        (reports_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        (reports_dir / "tuning_results.json").write_text(json.dumps(metrics["tuning_results"], indent=2), encoding="utf-8")

    write_phase1_readme(out, dataset_summary, validation_report, args.dataset_only, metrics)
    print("Validation report:")
    print(json.dumps(validation_report, indent=2))
    print("Dataset summary:")
    print(json.dumps(dataset_summary, indent=2))
    if args.dataset_only:
        print(f"\\nPhase 1 dataset-only run completed after validation. Outputs: {out.resolve()}")
    else:
        print(f"\\nDatasets, predictions, models, reports, and README written to: {out.resolve()}")


if __name__ == "__main__":
    main()
