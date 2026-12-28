"""Deterministic synthetic dataset generator for MediFlow AI (Member 2).

Generates relationally consistent, import-ready CSV datasets matching the
existing SQLAlchemy 2.0 models in backend/app/models/ without touching the
database, migrations, backend code, or Member 1's ML models.

IMPORTANT:
- All generated records are 100% FICTIONAL / SYNTHETIC — never live hospital data.
- Default scenario timestamp represents a June 2025 synthetic scenario
  (2025-06-30T06:00:00+00:00), immediately following Member 1's historical
  forecast window (2025-05-31 00:00 UTC .. 2025-06-29 20:00 UTC).
- Member 1's original historical forecast timestamps are preserved unchanged.

Usage (from MediFlow root):
    .\backend\venv\Scripts\python.exe mediflow_synthetic_data\generate_mediflow_data.py
    .\backend\venv\Scripts\python.exe mediflow_synthetic_data\generate_mediflow_data.py \
        --scenario-timestamp 2025-07-01T12:00:00+00:00 --seed 42
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.enums import (  # noqa: E402
    AllocationStatus,
    AmbulanceStatus,
    AmbulanceType,
    AuditActorType,
    EmergencySeverity,
    EmergencyStatus,
    HospitalOperationalStatus,
    HospitalResponseDecision,
    PatientSex,
    ResourceType,
    UserRole,
)

DEFAULT_SEED = 42
DEFAULT_SCENARIO_TIMESTAMP = "2025-06-30T06:00:00+00:00"
UUID_NAMESPACE = uuid.UUID("7f3c9d1e-2b4a-4e8c-9f10-5a6b7c8d9e0f")
OUT_DIR = Path(__file__).resolve().parent
IMPORT_DIR = OUT_DIR / "import_ready"
PROPOSED_DIR = OUT_DIR / "proposed_schema"
INTEGRATION_DIR = OUT_DIR / "integration"
VALIDATION_DIR = OUT_DIR / "validation"

DEFAULT_PREDICTIONS_DIR = Path(
    r"C:/Users/MOKSHITHA/.gemini/antigravity/brain/1c2570ed-cbad-420a-926a-ca4c1c126dd7/scratch/member1_models/predictions"
)

ACTIVE_ALLOC_STATUSES = {
    AllocationStatus.PENDING.value,
    AllocationStatus.RESERVED.value,
    AllocationStatus.CONFIRMED.value,
    AllocationStatus.EN_ROUTE.value,
    AllocationStatus.ARRIVED.value,
}

RESERVED_HELD_STATUSES = {
    AllocationStatus.RESERVED.value,
    AllocationStatus.CONFIRMED.value,
    AllocationStatus.EN_ROUTE.value,
    AllocationStatus.ARRIVED.value,
}

CITY_CLUSTERS = [
    ("Bengaluru", "Karnataka", "560", 12.9716, 77.5946),
    ("Mumbai", "Maharashtra", "400", 19.0760, 72.8777),
    ("Delhi", "Delhi", "110", 28.6139, 77.2090),
    ("Hyderabad", "Telangana", "500", 17.3850, 78.4867),
    ("Chennai", "Tamil Nadu", "600", 13.0827, 80.2707),
]

HOSPITAL_PREFIXES = [
    "Apex", "Sunrise", "Metro", "Lifeline", "Harmony", "Crestview", "Greenfield",
    "St. Jude", "Unity", "Harbor", "Summit", "CareFirst", "Beacon", "Vanguard",
    "Civic", "Nova", "Trident", "Pulse", "Solace", "PrimeCare", "Meridian",
    "Horizon", "Asterix", "ClearPath", "Vitality",
]
HOSPITAL_SUFFIXES = [
    "Multi-Specialty Hospital", "Trauma & Emergency Center", "Medical Institute",
    "Care Hospital", "General Hospital", "Heart & Neuro Center", "Surgical Institute",
    "Health City", "Emergency Medical Center", "Regional Hospital",
]

SPECIALTIES_POOL = [
    "emergency_medicine", "cardiology", "neurology", "trauma_surgery",
    "orthopedics", "critical_care", "pulmonology", "burns_care",
    "obstetrics_gynecology", "pediatrics", "general_surgery", "anaesthesiology",
    "nephrology", "radiology", "vascular_surgery",
]

FIRST_NAMES = [
    "Aarav", "Ananya", "Rohan", "Priya", "Vikram", "Sneha", "Karthik", "Divya",
    "Arjun", "Meera", "Siddharth", "Neha", "Rahul", "Kavya", "Aditya", "Pooja",
    "Nikhil", "Riya", "Suresh", "Lakshmi", "Manish", "Shreya", "Deepak", "Swati",
    "Varun", "Ishita", "Gaurav", "Nandini", "Harsh", "Tanvi", "Kiran", "Asha",
    "Pranav", "Bhavna", "Yash", "Sonal", "Rajesh", "Anjali", "Vivek", "Geeta",
]
LAST_NAMES = [
    "Sharma", "Patel", "Reddy", "Nair", "Iyer", "Gupta", "Rao", "Singh",
    "Verma", "Mehta", "Desai", "Kulkarni", "Joshi", "Pillai", "Menon", "Bhat",
    "Chopra", "Bose", "Das", "Kumar", "Hegde", "Chauhan", "Kapoor", "Malhotra",
]

BLOOD_TYPES = ["O+", "A+", "B+", "AB+", "O-", "A-", "B-", "AB-"]
ALLERGIES_POOL = [None, None, None, "Penicillin", "Sulfa drugs", "Aspirin", "Latex", "Iodine contrast", "Peanuts", "NSAIDs"]
CONDITIONS_POOL = [
    None, None, "Hypertension", "Type 2 Diabetes", "Asthma", "Coronary Artery Disease",
    "Chronic Kidney Disease", "Epilepsy", "COPD", "Hypertension, Type 2 Diabetes",
    "Atrial Fibrillation", "Hypothyroidism",
]
MEDICATIONS_POOL = [
    None, None, "Metformin", "Amlodipine", "Atorvastatin", "Salbutamol inhaler",
    "Aspirin 75mg", "Insulin glargine", "Levothyroxine", "Losartan",
    "Metoprolol, Aspirin 75mg", "Levetiracetam",
]

SCENARIOS = [
    {
        "emergency_type": "road_accident",
        "specialty": "trauma_surgery",
        "severity_weights": [("critical", 0.35), ("high", 0.40), ("medium", 0.20), ("low", 0.05)],
        "descriptions": [
            "Multi-vehicle highway collision with blunt force trauma",
            "Two-wheeler accident with suspected head injury and limb fracture",
            "Pedestrian struck at junction; active bleeding reported",
        ],
        "icu_prob": 0.45, "vent_prob": 0.25, "o2_prob": 0.65,
        "base_resources": {"emergency_bed": 1},
    },
    {
        "emergency_type": "cardiac_emergency",
        "specialty": "cardiology",
        "severity_weights": [("critical", 0.50), ("high", 0.35), ("medium", 0.15), ("low", 0.00)],
        "descriptions": [
            "Suspected acute myocardial infarction with radiating chest pain",
            "Sudden collapse with suspected cardiac arrest; CPR in progress",
            "Severe arrhythmia with hypotension and diaphoresis",
        ],
        "icu_prob": 0.70, "vent_prob": 0.30, "o2_prob": 0.90,
        "base_resources": {"emergency_bed": 1, "cardiac_monitor": 1},
    },
    {
        "emergency_type": "stroke",
        "specialty": "neurology",
        "severity_weights": [("critical", 0.45), ("high", 0.40), ("medium", 0.15), ("low", 0.00)],
        "descriptions": [
            "Acute facial droop, slurred speech, unilateral weakness",
            "Suspected hemorrhagic stroke with altered sensorium",
            "Sudden loss of balance and severe headache onset < 1 hour",
        ],
        "icu_prob": 0.65, "vent_prob": 0.35, "o2_prob": 0.75,
        "base_resources": {"emergency_bed": 1, "ct_scanner": 1},
    },
    {
        "emergency_type": "burns",
        "specialty": "burns_care",
        "severity_weights": [("critical", 0.30), ("high", 0.45), ("medium", 0.20), ("low", 0.05)],
        "descriptions": [
            "Thermal burns covering ~30% body surface area from kitchen fire",
            "Industrial chemical burn exposure requiring airway monitoring",
            "Electrical burn injury with suspected internal trauma",
        ],
        "icu_prob": 0.50, "vent_prob": 0.30, "o2_prob": 0.80,
        "base_resources": {"emergency_bed": 1},
    },
    {
        "emergency_type": "respiratory_emergency",
        "specialty": "pulmonology",
        "severity_weights": [("critical", 0.35), ("high", 0.45), ("medium", 0.15), ("low", 0.05)],
        "descriptions": [
            "Severe acute asthma exacerbation with SpO2 below 88%",
            "Acute respiratory distress syndrome requiring urgent support",
            "COPD flare-up with cyanosis and accessory muscle use",
        ],
        "icu_prob": 0.55, "vent_prob": 0.55, "o2_prob": 0.95,
        "base_resources": {"emergency_bed": 1},
    },
    {
        "emergency_type": "trauma",
        "specialty": "orthopedics",
        "severity_weights": [("critical", 0.20), ("high", 0.40), ("medium", 0.30), ("low", 0.10)],
        "descriptions": [
            "Fall from height at construction site with pelvic fracture",
            "Workplace machinery crush injury to upper extremity",
            "Severe laceration and suspected internal hemorrhage",
        ],
        "icu_prob": 0.30, "vent_prob": 0.15, "o2_prob": 0.50,
        "base_resources": {"emergency_bed": 1},
    },
    {
        "emergency_type": "maternal_emergency",
        "specialty": "obstetrics_gynecology",
        "severity_weights": [("critical", 0.35), ("high", 0.45), ("medium", 0.20), ("low", 0.00)],
        "descriptions": [
            "Postpartum hemorrhage requiring immediate stabilization",
            "Severe preeclampsia with elevated BP and visual disturbances",
            "Obstructed labor transfer requiring emergency cesarean team",
        ],
        "icu_prob": 0.35, "vent_prob": 0.10, "o2_prob": 0.65,
        "base_resources": {"emergency_bed": 1, "operating_theater": 1},
    },
]

ACCEPT_NOTES = [
    "ER bay and specialist team alerted.",
    "Prepared for immediate handover at trauma entrance.",
    "ICU team standing by with ventilator primed.",
]
CONDITIONAL_NOTES = [
    ("Accepted pending senior cardiologist arrival.", "Transfer via cardiac ambulance only"),
    ("Accepted with temporary stabilization bay.", "May step down to HDU after CT triage"),
    ("Accepted conditional on blood unit confirmation.", "Notify blood bank 10 min prior"),
]
REJECT_REASONS = [
    "Required specialist currently scrubbed in emergency OT.",
    "Temporary oxygen manifold pressure drop in ward B.",
    "Surge capacity triggered by prior multi-casualty arrival.",
    "Imaging suite undergoing unscheduled calibration.",
]


def det_uuid(label: str) -> str:
    return str(uuid.uuid5(UUID_NAMESPACE, label))


def parse_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str:
    return dt.astimezone(timezone.utc).isoformat() if dt is not None else ""


def clamp_dt(dt: datetime, low: datetime, high: datetime) -> datetime:
    if dt < low:
        return low
    if dt > high:
        return high
    return dt


def weighted_choice(rng: random.Random, options: list[tuple[str, float]]) -> str:
    return rng.choices([o[0] for o in options], weights=[o[1] for o in options], k=1)[0]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 2)


def rand_name(rng: random.Random) -> str:
    return f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"


def rand_phone(rng: random.Random) -> str:
    return f"+91-9{rng.randint(100000000, 999999999)}"


def json_str(val) -> str:
    return "" if val is None else json.dumps(val, ensure_ascii=False)


def bool_str(val: bool) -> str:
    return "true" if val else "false"


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def load_member1_capacity_hints(pred_dir: Path) -> tuple[dict[str, float], dict[str, float]]:
    gen_max: dict[str, float] = collections.defaultdict(float)
    icu_max: dict[str, float] = collections.defaultdict(float)

    for fname, target in [
        ("general_beds_predictions.csv", gen_max),
        ("icu_beds_predictions.csv", icu_max),
    ]:
        p = pred_dir / fname
        if not p.exists():
            continue
        with p.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                val = float(r["actual"])
                if val > target[r["hospital_id"]]:
                    target[r["hospital_id"]] = val
    return gen_max, icu_max


def build_forecast_mappings(
    pred_dir: Path,
    hospital_lookup: dict[str, tuple[str, str]],
) -> dict[str, int]:
    """Copy Member 1's historical forecasts verbatim with hospital_uuid added.
    Original forecast timestamps are NEVER altered."""
    counts: dict[str, int] = {}
    mapping_files = [
        ("general_beds_predictions.csv", "general_beds_forecast_mapping.csv"),
        ("icu_beds_predictions.csv", "icu_beds_forecast_mapping.csv"),
        ("emergency_demand_predictions.csv", "emergency_demand_forecast_mapping.csv"),
    ]
    for src_name, dst_name in mapping_files:
        src = pred_dir / src_name
        dst = INTEGRATION_DIR / dst_name
        if not src.exists():
            raise FileNotFoundError(f"Missing Member 1 prediction file: {src}")
        row_count = 0
        with src.open(encoding="utf-8") as fin, dst.open("w", newline="", encoding="utf-8") as fout:
            reader = csv.DictReader(fin)
            out_fields = [
                "hospital_code",
                "hospital_uuid",
                "hospital_name",
                "forecast_origin_timestamp_utc",
                "target_start_timestamp_utc",
                "target_end_timestamp_utc",
                "actual_historical_synthetic",
                "predicted",
                "baseline_predicted",
                "is_synthetic",
                "data_category",
            ]
            writer = csv.DictWriter(fout, fieldnames=out_fields)
            writer.writeheader()
            for r in reader:
                code = r["hospital_id"]
                h_uuid, h_name = hospital_lookup[code]
                writer.writerow(
                    {
                        "hospital_code": code,
                        "hospital_uuid": h_uuid,
                        "hospital_name": h_name,
                        "forecast_origin_timestamp_utc": r["forecast_origin_timestamp_utc"],
                        "target_start_timestamp_utc": r["target_start_timestamp_utc"],
                        "target_end_timestamp_utc": r["target_end_timestamp_utc"],
                        "actual_historical_synthetic": r["actual"],
                        "predicted": r["predicted"],
                        "baseline_predicted": r["baseline_predicted"],
                        "is_synthetic": r["is_synthetic"],
                        "data_category": "ml_forecast_output",
                    }
                )
                row_count += 1
        counts[dst_name] = row_count
    return counts


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate MediFlow AI synthetic datasets.")
    parser.add_argument(
        "--scenario-timestamp",
        default=DEFAULT_SCENARIO_TIMESTAMP,
        help="ISO-8601 UTC anchor timestamp for the synthetic operational scenario "
             f"(default: {DEFAULT_SCENARIO_TIMESTAMP}).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic random seed (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--predictions-dir",
        type=Path,
        default=DEFAULT_PREDICTIONS_DIR,
        help="Directory containing Member 1's prediction CSV files.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    scenario_ts = parse_utc(args.scenario_timestamp)
    pred_dir = args.predictions_dir
    rng = random.Random(args.seed)

    for d in [IMPORT_DIR, PROPOSED_DIR, INTEGRATION_DIR, VALIDATION_DIR]:
        d.mkdir(parents=True, exist_ok=True)

    gen_max, icu_max = load_member1_capacity_hints(pred_dir)

    # Raw audit collector (sorted chronologically before assigning final IDs)
    audit_events: list[dict] = []

    def queue_audit(
        *,
        action: str,
        entity_type: str,
        entity_id: str | None,
        emergency_id: str | None,
        created_at: datetime,
        actor_type: str,
        actor_user_id: str | None = None,
        actor_label: str | None = None,
        previous_state: dict | None = None,
        new_state: dict | None = None,
        metadata_json: dict | None = None,
    ) -> None:
        assert created_at <= scenario_ts, f"Audit timestamp {created_at} exceeds scenario_ts {scenario_ts} for {action}"
        audit_events.append(
            {
                "_sort_ts": created_at,
                "actor_user_id": actor_user_id or "",
                "actor_type": actor_type,
                "actor_label": actor_label or "",
                "action": action,
                "entity_type": entity_type,
                "entity_id": entity_id or "",
                "emergency_id": emergency_id or "",
                "previous_state": json_str(previous_state),
                "new_state": json_str(new_state),
                "metadata_json": json_str(metadata_json),
                "ip_address": "",
                "created_at": iso(created_at),
            }
        )

    # ------------------------------------------------------------------
    # A. HOSPITALS (50 hospitals: H001 - H050)
    # ------------------------------------------------------------------
    hospitals: list[dict] = []
    hospital_meta: dict[str, dict] = {}
    used_names: set[str] = set()

    for i in range(1, 51):
        code = f"H{i:03d}"
        h_uuid = det_uuid(f"hospital:{code}")
        city, state, pin_prefix, base_lat, base_lon = CITY_CLUSTERS[(i - 1) % len(CITY_CLUSTERS)]

        while True:
            name = f"{rng.choice(HOSPITAL_PREFIXES)} {rng.choice(HOSPITAL_SUFFIXES)} {city}"
            if name not in used_names:
                used_names.add(name)
                break

        lat = round(base_lat + rng.uniform(-0.11, 0.11), 6)
        lon = round(base_lon + rng.uniform(-0.11, 0.11), 6)

        if i in {18, 37}:
            op_status = HospitalOperationalStatus.DIVERTING.value
            accepting = False
        elif i == 44:
            op_status = HospitalOperationalStatus.MAINTENANCE.value
            accepting = False
        elif i == 49:
            op_status = HospitalOperationalStatus.OFFLINE.value
            accepting = False
        elif i in {6, 13, 25, 31, 41}:
            op_status = HospitalOperationalStatus.OVERLOADED.value
            accepting = True
        else:
            op_status = HospitalOperationalStatus.ACTIVE.value
            accepting = True

        g_hint = gen_max.get(code, 120.0)
        if g_hint >= 220:
            trauma_level, h_type = 1, "trauma_center"
        elif g_hint >= 140:
            trauma_level, h_type = 2, "general"
        else:
            trauma_level = rng.choice([2, 3, 4])
            h_type = rng.choice(["general", "specialty", "trauma_center"])

        core_specs = ["emergency_medicine", "critical_care", "general_surgery", "anaesthesiology"]
        extra_specs = rng.sample([s for s in SPECIALTIES_POOL if s not in core_specs], k=rng.randint(3, 6))
        specs = sorted(core_specs + extra_specs)

        created_at = scenario_ts - timedelta(days=rng.randint(180, 420))
        updated_at = scenario_ts - timedelta(hours=rng.randint(1, 24))

        row = {
            "id": h_uuid,
            "name": name,
            "code": code,
            "address": f"{rng.randint(10, 450)} Healthcare Avenue, Sector {rng.randint(1, 18)}",
            "city": city,
            "state": state,
            "postal_code": f"{pin_prefix}{rng.randint(10, 99):02d}1",
            "latitude": f"{lat:.6f}",
            "longitude": f"{lon:.6f}",
            "phone": f"+91-80-{rng.randint(22000000, 49999999)}",
            "emergency_hotline": f"108-{i:03d}",
            "email": f"emergency.{code.lower()}@mediflow-demo.local",
            "hospital_type": h_type,
            "trauma_level": trauma_level,
            "operational_status": op_status,
            "is_accepting_emergencies": bool_str(accepting),
            "specialties": json_str(specs),
            "created_at": iso(created_at),
            "updated_at": iso(updated_at),
        }
        hospitals.append(row)
        hospital_meta[code] = {"id": h_uuid, "name": name, "lat": lat, "lon": lon}

        queue_audit(
            action="hospital.registered",
            entity_type="hospital",
            entity_id=h_uuid,
            emergency_id=None,
            created_at=created_at,
            actor_type=AuditActorType.SYSTEM.value,
            actor_label="registry_bootstrap",
            new_state={"code": code, "operational_status": op_status, "is_accepting_emergencies": accepting},
        )

    # ------------------------------------------------------------------
    # B. HOSPITAL RESOURCES (50 x 11 = 550 rows)
    # ------------------------------------------------------------------
    resources: list[dict] = []
    resource_index: dict[tuple[str, str], dict] = {}

    for h in hospitals:
        code = h["code"]
        h_uuid = h["id"]
        g_scale = max(60, int(math.ceil(gen_max.get(code, 120.0) * 1.15)))
        i_scale = max(12, int(math.ceil(icu_max.get(code, 20.0) * 1.20)))
        op_status = h["operational_status"]

        for rtype in [r.value for r in ResourceType]:
            if rtype == ResourceType.GENERAL_BED.value:
                total = g_scale
            elif rtype == ResourceType.ICU_BED.value:
                total = i_scale
            elif rtype == ResourceType.EMERGENCY_BED.value:
                total = max(10, int(round(i_scale * 0.85)))
            elif rtype == ResourceType.VENTILATOR.value:
                total = max(8, int(round(i_scale * 0.80)))
            elif rtype == ResourceType.OXYGEN_UNIT.value:
                total = max(20, int(round(g_scale * 0.45)))
            elif rtype == ResourceType.OPERATING_THEATER.value:
                total = max(3, rng.randint(4, 10))
            elif rtype == ResourceType.BLOOD_UNIT.value:
                total = rng.randint(30, 120)
            elif rtype == ResourceType.CARDIAC_MONITOR.value:
                total = max(10, int(round(i_scale * 1.1)))
            elif rtype == ResourceType.DEFIBRILLATOR.value:
                total = rng.randint(5, 18)
            elif rtype == ResourceType.CT_SCANNER.value:
                total = rng.randint(1, 4)
            elif rtype == ResourceType.MRI_SCANNER.value:
                total = rng.randint(1, 3)
            else:
                total = rng.randint(5, 20)

            if op_status in {HospitalOperationalStatus.OFFLINE.value, HospitalOperationalStatus.MAINTENANCE.value}:
                avail = 0
            elif op_status == HospitalOperationalStatus.OVERLOADED.value:
                avail = rng.randint(0, max(1, int(total * 0.15)))
            elif op_status == HospitalOperationalStatus.DIVERTING.value:
                avail = rng.randint(0, max(1, int(total * 0.20)))
            else:
                avail = rng.randint(max(2, int(total * 0.25)), max(3, int(total * 0.65)))
            avail = min(avail, total)

            res_id = det_uuid(f"resource:{code}:{rtype}")
            created_at = datetime.fromisoformat(h["created_at"]) + timedelta(hours=1)
            verified_at = scenario_ts - timedelta(minutes=rng.randint(5, 90))
            row = {
                "id": res_id,
                "hospital_id": h_uuid,
                "resource_type": rtype,
                "total_quantity": total,
                "available_quantity": avail,
                "reserved_quantity": 0,
                "version": rng.randint(2, 12),
                "notes": f"Synthetic scenario operational inventory for {code} (NOT live data)",
                "last_verified_at": iso(verified_at),
                "created_at": iso(created_at),
                "updated_at": iso(verified_at),
            }
            resources.append(row)
            resource_index[(h_uuid, rtype)] = row

    # ------------------------------------------------------------------
    # C. USERS (280 users across all 6 roles; NO passwords stored)
    # ------------------------------------------------------------------
    users: list[dict] = []
    dispatchers: list[dict] = []
    paramedics: list[dict] = []
    hospital_responders: dict[str, list[dict]] = collections.defaultdict(list)
    used_emails: set[str] = set()

    def add_user(role: str, hospital_id: str | None, tag: str) -> dict:
        uid = det_uuid(f"user:{tag}")
        auth_uid = det_uuid(f"supabase_auth:{tag}")
        email = f"{tag}@mediflow-demo.local"
        assert email not in used_emails
        used_emails.add(email)
        created_at = scenario_ts - timedelta(days=rng.randint(60, 300))
        updated_at = clamp_dt(created_at + timedelta(days=rng.randint(1, 30)), created_at, scenario_ts)
        row = {
            "id": uid,
            "auth_user_id": auth_uid,
            "email": email,
            "full_name": rand_name(rng),
            "phone": rand_phone(rng),
            "role": role,
            "hospital_id": hospital_id or "",
            "is_active": "true",
            "created_at": iso(created_at),
            "updated_at": iso(updated_at),
        }
        users.append(row)
        return row

    for i in range(1, 3):
        add_user(UserRole.ADMIN.value, None, f"admin.{i:02d}")
    for i in range(1, 13):
        dispatchers.append(add_user(UserRole.DISPATCHER.value, None, f"dispatcher.{i:02d}"))
    for i in range(1, 7):
        add_user(UserRole.VIEWER.value, None, f"viewer.{i:02d}")
    for h in hospitals:
        code = h["code"].lower()
        for j in range(1, 3):
            u_staff = add_user(UserRole.HOSPITAL_STAFF.value, h["id"], f"staff.{code}.{j}")
            u_doc = add_user(UserRole.DOCTOR.value, h["id"], f"doctor.{code}.{j}")
            hospital_responders[h["id"]].extend([u_staff, u_doc])
    for i in range(1, 61):
        h = hospitals[(i - 1) % len(hospitals)]
        paramedics.append(add_user(UserRole.PARAMEDIC.value, h["id"], f"paramedic.{i:03d}"))

    # Full baseline resource.updated audits (all 550 resources)
    for res in resources:
        queue_audit(
            action="resource.updated",
            entity_type="hospital_resource",
            entity_id=res["id"],
            emergency_id=None,
            created_at=datetime.fromisoformat(res["last_verified_at"]),
            actor_type=AuditActorType.USER.value,
            actor_user_id=hospital_responders[res["hospital_id"]][0]["id"],
            actor_label="inventory_sync",
            new_state={
                "resource_type": res["resource_type"],
                "total_quantity": res["total_quantity"],
                "available_quantity": res["available_quantity"],
                "reserved_quantity": res["reserved_quantity"],
                "scenario_timestamp": iso(scenario_ts),
            },
        )

    # ------------------------------------------------------------------
    # D. AMBULANCES (150 ambulances: 3 per hospital)
    # ------------------------------------------------------------------
    ambulances: list[dict] = []
    state_plate = {
        "Karnataka": "KA", "Maharashtra": "MH", "Delhi": "DL",
        "Telangana": "TS", "Tamil Nadu": "TN",
    }
    amb_types = [
        (AmbulanceType.BASIC.value, 0.30),
        (AmbulanceType.ADVANCED.value, 0.35),
        (AmbulanceType.ICU.value, 0.25),
        (AmbulanceType.NEONATAL.value, 0.06),
        (AmbulanceType.AIR.value, 0.04),
    ]
    amb_statuses = [
        (AmbulanceStatus.AVAILABLE.value, 0.58),
        (AmbulanceStatus.DISPATCHED.value, 0.07),
        (AmbulanceStatus.EN_ROUTE_TO_PATIENT.value, 0.07),
        (AmbulanceStatus.AT_SCENE.value, 0.06),
        (AmbulanceStatus.TRANSPORTING.value, 0.07),
        (AmbulanceStatus.AT_HOSPITAL.value, 0.05),
        (AmbulanceStatus.MAINTENANCE.value, 0.06),
        (AmbulanceStatus.OFFLINE.value, 0.04),
    ]

    for idx in range(1, 151):
        h = hospitals[(idx - 1) % len(hospitals)]
        h_meta = hospital_meta[h["code"]]
        st_code = state_plate[h["state"]]
        amb_id = det_uuid(f"ambulance:{idx:03d}")
        atype = weighted_choice(rng, amb_types)
        astatus = weighted_choice(rng, amb_statuses)
        has_vent = atype in {AmbulanceType.ICU.value, AmbulanceType.AIR.value} or (
            atype == AmbulanceType.ADVANCED.value and rng.random() < 0.45
        )
        lat = round(h_meta["lat"] + rng.uniform(-0.08, 0.08), 6)
        lon = round(h_meta["lon"] + rng.uniform(-0.08, 0.08), 6)
        paramedic = paramedics[(idx - 1) % len(paramedics)] if rng.random() < 0.85 else None
        created_at = datetime.fromisoformat(h["created_at"]) + timedelta(days=10)
        last_loc = scenario_ts - timedelta(minutes=rng.randint(1, 45))

        ambulances.append(
            {
                "id": amb_id,
                "vehicle_number": f"{st_code}-{10 + (idx % 40):02d}-EM-{1000 + idx}",
                "call_sign": f"MFL-{idx:03d}",
                "home_hospital_id": h["id"],
                "assigned_paramedic_id": paramedic["id"] if paramedic else "",
                "ambulance_type": atype,
                "status": astatus,
                "has_ventilator": bool_str(has_vent),
                "has_oxygen": bool_str(True),
                "has_defibrillator": bool_str(atype != AmbulanceType.NEONATAL.value or rng.random() < 0.5),
                "current_latitude": f"{lat:.6f}",
                "current_longitude": f"{lon:.6f}",
                "last_location_at": iso(last_loc),
                "created_at": iso(created_at),
                "updated_at": iso(last_loc),
            }
        )

    # ------------------------------------------------------------------
    # E. PATIENTS (500 patients, 50 unidentified)
    # ------------------------------------------------------------------
    patients: list[dict] = []
    for idx in range(1, 501):
        pid = det_uuid(f"patient:{idx:04d}")
        unidentified = idx % 10 == 0
        created_at = scenario_ts - timedelta(hours=rng.randint(4, 240))
        if unidentified:
            row = {
                "id": pid,
                "external_reference": "",
                "full_name": "",
                "age": "",
                "sex": PatientSex.UNKNOWN.value,
                "blood_type": "",
                "phone": "",
                "emergency_contact_name": "",
                "emergency_contact_phone": "",
                "allergies": "",
                "medical_conditions": "",
                "current_medications": "",
                "notes": "Unidentified synthetic emergency patient pending verification.",
                "created_at": iso(created_at),
                "updated_at": iso(created_at),
            }
        else:
            updated_at = clamp_dt(created_at + timedelta(minutes=rng.randint(5, 120)), created_at, scenario_ts)
            row = {
                "id": pid,
                "external_reference": f"PT-SYN-{idx:05d}",
                "full_name": rand_name(rng),
                "age": rng.randint(1, 88),
                "sex": rng.choice([PatientSex.MALE.value, PatientSex.FEMALE.value, PatientSex.OTHER.value])
                if rng.random() < 0.03
                else rng.choice([PatientSex.MALE.value, PatientSex.FEMALE.value]),
                "blood_type": rng.choice(BLOOD_TYPES),
                "phone": rand_phone(rng),
                "emergency_contact_name": rand_name(rng),
                "emergency_contact_phone": rand_phone(rng),
                "allergies": rng.choice(ALLERGIES_POOL) or "",
                "medical_conditions": rng.choice(CONDITIONS_POOL) or "",
                "current_medications": rng.choice(MEDICATIONS_POOL) or "",
                "notes": "",
                "created_at": iso(created_at),
                "updated_at": iso(updated_at),
            }
        patients.append(row)

    # ------------------------------------------------------------------
    # F. EMERGENCIES (500 realistic cases; temporally bounded <= scenario_ts)
    # ------------------------------------------------------------------
    emergencies: list[dict] = []
    em_statuses = [
        (EmergencyStatus.REPORTED.value, 0.12),
        (EmergencyStatus.TRIAGED.value, 0.10),
        (EmergencyStatus.ALLOCATING.value, 0.12),
        (EmergencyStatus.ALLOCATED.value, 0.22),
        (EmergencyStatus.IN_TRANSIT.value, 0.12),
        (EmergencyStatus.ARRIVED.value, 0.08),
        (EmergencyStatus.RESOLVED.value, 0.20),
        (EmergencyStatus.CANCELLED.value, 0.04),
    ]

    for idx in range(1, 501):
        em_id = det_uuid(f"emergency:{idx:04d}")
        scenario = rng.choice(SCENARIOS)
        severity = weighted_choice(rng, scenario["severity_weights"])
        status = weighted_choice(rng, em_statuses)
        city, _state, _pin, base_lat, base_lon = CITY_CLUSTERS[(idx - 1) % len(CITY_CLUSTERS)]
        plat = round(base_lat + rng.uniform(-0.14, 0.14), 6)
        plon = round(base_lon + rng.uniform(-0.14, 0.14), 6)

        needs_icu = rng.random() < scenario["icu_prob"]
        needs_vent = rng.random() < scenario["vent_prob"]
        needs_o2 = rng.random() < scenario["o2_prob"]

        req_res = dict(scenario["base_resources"])
        req_res[ResourceType.ICU_BED.value if needs_icu else ResourceType.GENERAL_BED.value] = 1
        if needs_vent:
            req_res[ResourceType.VENTILATOR.value] = 1
        if needs_o2:
            req_res[ResourceType.OXYGEN_UNIT.value] = 1

        patient = patients[idx - 1]
        reporter = rng.choice(dispatchers if rng.random() < 0.7 else paramedics)

        # Ensure sufficient historical window before scenario_ts so all transitions stay <= scenario_ts
        if status == EmergencyStatus.RESOLVED.value:
            reported_at = scenario_ts - timedelta(hours=rng.randint(6, 72))
            resolved_at = clamp_dt(reported_at + timedelta(minutes=rng.randint(60, 240)), reported_at, scenario_ts)
            updated_at = resolved_at
        elif status == EmergencyStatus.CANCELLED.value:
            reported_at = scenario_ts - timedelta(hours=rng.randint(2, 60))
            resolved_at = None
            updated_at = clamp_dt(reported_at + timedelta(minutes=rng.randint(15, 45)), reported_at, scenario_ts)
        else:
            reported_at = scenario_ts - timedelta(minutes=rng.randint(40, 60 * 48))
            resolved_at = None
            updated_at = clamp_dt(reported_at + timedelta(minutes=rng.randint(5, 25)), reported_at, scenario_ts)

        row = {
            "id": em_id,
            "case_number": f"MF-2025-{idx:05d}",
            "patient_id": patient["id"],
            "reported_by_user_id": reporter["id"],
            "emergency_type": scenario["emergency_type"],
            "severity": severity,
            "status": status,
            "description": rng.choice(scenario["descriptions"]),
            "pickup_address": f"{rng.randint(1, 250)} Main Road, {city}",
            "pickup_latitude": f"{plat:.6f}",
            "pickup_longitude": f"{plon:.6f}",
            "required_specialty": scenario["specialty"],
            "required_resources": json_str(req_res),
            "needs_icu": bool_str(needs_icu),
            "needs_ventilator": bool_str(needs_vent),
            "needs_oxygen": bool_str(needs_o2),
            "reported_at": iso(reported_at),
            "resolved_at": iso(resolved_at),
            "created_at": iso(reported_at),
            "updated_at": iso(updated_at),
        }
        emergencies.append(row)

        # Complete emergency.created audit coverage (500/500!)
        queue_audit(
            action="emergency.created",
            entity_type="emergency",
            entity_id=em_id,
            emergency_id=em_id,
            created_at=reported_at,
            actor_type=AuditActorType.USER.value,
            actor_user_id=reporter["id"],
            actor_label="dispatch_intake",
            new_state={
                "case_number": row["case_number"],
                "severity": severity,
                "status": EmergencyStatus.REPORTED.value,
                "emergency_type": scenario["emergency_type"],
            },
        )
        # Status progression audit for every emergency past 'reported'
        if status != EmergencyStatus.REPORTED.value:
            prog_ts = clamp_dt(reported_at + timedelta(minutes=2), reported_at, updated_at)
            queue_audit(
                action="emergency.status_updated",
                entity_type="emergency",
                entity_id=em_id,
                emergency_id=em_id,
                created_at=prog_ts if status != EmergencyStatus.RESOLVED.value else updated_at,
                actor_type=AuditActorType.AI_AGENT.value if status in {EmergencyStatus.TRIAGED.value, EmergencyStatus.ALLOCATING.value} else AuditActorType.USER.value,
                actor_user_id=None if status in {EmergencyStatus.TRIAGED.value, EmergencyStatus.ALLOCATING.value} else reporter["id"],
                actor_label="triage_agent" if status in {EmergencyStatus.TRIAGED.value, EmergencyStatus.ALLOCATING.value} else "dispatch_ops",
                previous_state={"status": EmergencyStatus.REPORTED.value},
                new_state={"status": status},
            )

    # ------------------------------------------------------------------
    # G. ALLOCATIONS (300), H. HOSPITAL RESPONSES, I. COMPLETE AUDIT TRAIL
    # ------------------------------------------------------------------
    allocations: list[dict] = []
    hospital_responses: list[dict] = []
    used_active_emergencies: set[str] = set()
    accepting_hospitals = [h for h in hospitals if h["is_accepting_emergencies"] == "true"]
    alloc_idx = 0

    def emit_allocation_record(
        *,
        em: dict,
        hospital: dict,
        resource: dict,
        status: str,
        alloc_at: datetime,
        expires_at: datetime,
        confirmed_at: datetime | None,
        completed_at: datetime | None,
        updated_at: datetime,
        rationale: str,
        priority_score: float,
    ) -> tuple[dict, datetime, datetime]:
        nonlocal alloc_idx
        alloc_idx += 1
        a_id = det_uuid(f"allocation:{alloc_idx:04d}")
        plat, plon = float(em["pickup_latitude"]), float(em["pickup_longitude"])
        dist = haversine_km(plat, plon, float(hospital["latitude"]), float(hospital["longitude"]))
        eta = max(4, int(round(dist * 2.0 + rng.randint(1, 6))))
        amb = rng.choice(ambulances)
        rec = {
            "id": a_id,
            "emergency_id": em["id"],
            "hospital_id": hospital["id"],
            "resource_id": resource["id"],
            "ambulance_id": amb["id"],
            "created_by_user_id": em["reported_by_user_id"],
            "quantity_allocated": 1,
            "status": status,
            "priority_score": f"{priority_score:.3f}",
            "distance_km": f"{dist:.2f}",
            "estimated_eta_minutes": eta,
            "rationale": rationale,
            "revalidation_version": resource["version"],
            "revalidated_at": iso(alloc_at),
            "reservation_expires_at": iso(expires_at),
            "allocated_at": iso(alloc_at),
            "confirmed_at": iso(confirmed_at),
            "completed_at": iso(completed_at),
            "created_at": iso(alloc_at),
            "updated_at": iso(updated_at),
        }
        allocations.append(rec)

        queue_audit(
            action="allocation.created",
            entity_type="allocation",
            entity_id=a_id,
            emergency_id=em["id"],
            created_at=alloc_at,
            actor_type=AuditActorType.AI_AGENT.value,
            actor_label="allocation_agent",
            new_state={
                "hospital_id": hospital["id"],
                "resource_id": resource["id"],
                "status": status,
                "quantity_allocated": 1,
                "revalidation_version": resource["version"],
            },
        )
        if status != AllocationStatus.PENDING.value:
            queue_audit(
                action="resource.reserved",
                entity_type="hospital_resource",
                entity_id=resource["id"],
                emergency_id=em["id"],
                created_at=alloc_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_manager",
                metadata_json={"quantity": 1, "revalidation_version": resource["version"]},
            )
        return rec, dist, eta

    shuffled_ems = list(emergencies)
    rng.shuffle(shuffled_ems)

    for em in shuffled_ems:
        if len(allocations) >= 300:
            break
        em_id = em["id"]
        plat, plon = float(em["pickup_latitude"]), float(em["pickup_longitude"])
        candidates = sorted(
            accepting_hospitals,
            key=lambda h: haversine_km(plat, plon, float(h["latitude"]), float(h["longitude"])),
        )[:6]
        primary_res_type = ResourceType.ICU_BED.value if em["needs_icu"] == "true" else ResourceType.GENERAL_BED.value
        em_st = em["status"]

        if em_st == EmergencyStatus.RESOLVED.value:
            desired_status = AllocationStatus.COMPLETED.value
        elif em_st == EmergencyStatus.CANCELLED.value:
            desired_status = AllocationStatus.CANCELLED.value
        elif em_st == EmergencyStatus.ARRIVED.value:
            desired_status = AllocationStatus.ARRIVED.value
        elif em_st == EmergencyStatus.IN_TRANSIT.value:
            desired_status = AllocationStatus.EN_ROUTE.value
        elif em_st == EmergencyStatus.ALLOCATED.value:
            desired_status = rng.choice([AllocationStatus.RESERVED.value, AllocationStatus.CONFIRMED.value, AllocationStatus.PENDING.value])
        elif em_st == EmergencyStatus.ALLOCATING.value:
            desired_status = rng.choice([AllocationStatus.REJECTED.value, AllocationStatus.EXPIRED.value])
        else:
            continue

        reported_dt = datetime.fromisoformat(em["reported_at"])

        # Optional initial rejected attempt before active allocation
        if desired_status in ACTIVE_ALLOC_STATUSES and len(allocations) <= 298 and rng.random() < 0.22:
            rej_h = candidates[0]
            rej_res = resource_index[(rej_h["id"], primary_res_type)]
            rej_alloc_at = clamp_dt(reported_dt + timedelta(minutes=2), reported_dt, scenario_ts - timedelta(minutes=12))
            rej_resp_at = clamp_dt(rej_alloc_at + timedelta(minutes=rng.randint(2, 6)), rej_alloc_at, scenario_ts - timedelta(minutes=6))
            rej_expires = rej_alloc_at + timedelta(minutes=15)
            rej_actor = rng.choice(hospital_responders[rej_h["id"]])

            rej_rec, _d, _e = emit_allocation_record(
                em=em,
                hospital=rej_h,
                resource=rej_res,
                status=AllocationStatus.REJECTED.value,
                alloc_at=rej_alloc_at,
                expires_at=rej_expires,
                confirmed_at=None,
                completed_at=None,
                updated_at=rej_resp_at,
                rationale=f"AI initial rank #1 candidate {rej_h['code']} for {em['required_specialty']}.",
                priority_score=rng.uniform(62, 86),
            )
            hospital_responses.append(
                {
                    "id": det_uuid(f"hresp:{len(hospital_responses) + 1:04d}"),
                    "allocation_id": rej_rec["id"],
                    "hospital_id": rej_h["id"],
                    "responded_by_user_id": rej_actor["id"],
                    "decision": HospitalResponseDecision.REJECTED.value,
                    "reason": rng.choice(REJECT_REASONS),
                    "conditions": "",
                    "confirmed_eta_minutes": "",
                    "responded_at": iso(rej_resp_at),
                    "created_at": iso(rej_resp_at),
                    "updated_at": iso(rej_resp_at),
                }
            )
            queue_audit(
                action="allocation.rejected",
                entity_type="allocation",
                entity_id=rej_rec["id"],
                emergency_id=em_id,
                created_at=rej_resp_at,
                actor_type=AuditActorType.USER.value,
                actor_user_id=rej_actor["id"],
                previous_state={"status": AllocationStatus.RESERVED.value},
                new_state={"status": AllocationStatus.REJECTED.value},
            )
            queue_audit(
                action="resource.released",
                entity_type="hospital_resource",
                entity_id=rej_res["id"],
                emergency_id=em_id,
                created_at=rej_resp_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_manager",
                metadata_json={"quantity": 1, "reason": "hospital_rejected"},
            )
            candidates = candidates[1:]
            base_alloc_start = rej_resp_at + timedelta(minutes=1)
        else:
            base_alloc_start = reported_dt + timedelta(minutes=rng.randint(3, 10))

        if len(allocations) >= 300:
            break
        if desired_status in ACTIVE_ALLOC_STATUSES and em_id in used_active_emergencies:
            continue

        chosen_h = None
        chosen_res = None
        for ch in candidates:
            res = resource_index[(ch["id"], primary_res_type)]
            if desired_status in RESERVED_HELD_STATUSES:
                if res["available_quantity"] >= 1:
                    chosen_h, chosen_res = ch, res
                    break
            else:
                chosen_h, chosen_res = ch, res
                break

        if chosen_h is None or chosen_res is None:
            continue

        if desired_status in RESERVED_HELD_STATUSES:
            chosen_res["available_quantity"] -= 1
            chosen_res["reserved_quantity"] += 1
        if desired_status in ACTIVE_ALLOC_STATUSES:
            used_active_emergencies.add(em_id)

        alloc_at = clamp_dt(base_alloc_start, reported_dt, scenario_ts - timedelta(minutes=5))
        confirmed_at = None
        completed_at = None
        updated_at = alloc_at

        # Temporally consistent TTL: active pending/reserved expire AFTER scenario_ts
        if desired_status in {AllocationStatus.PENDING.value, AllocationStatus.RESERVED.value}:
            expires_at = scenario_ts + timedelta(minutes=rng.randint(5, 20))
        elif desired_status == AllocationStatus.EXPIRED.value:
            expires_at = clamp_dt(alloc_at + timedelta(minutes=15), alloc_at + timedelta(minutes=1), scenario_ts - timedelta(minutes=1))
        else:
            expires_at = alloc_at + timedelta(minutes=15)

        if desired_status in {AllocationStatus.CONFIRMED.value, AllocationStatus.EN_ROUTE.value, AllocationStatus.ARRIVED.value, AllocationStatus.COMPLETED.value}:
            confirmed_at = clamp_dt(alloc_at + timedelta(minutes=rng.randint(2, 8)), alloc_at, scenario_ts - timedelta(minutes=2))
            updated_at = confirmed_at
        if desired_status == AllocationStatus.COMPLETED.value:
            resolved_dt = datetime.fromisoformat(em["resolved_at"])
            completed_at = clamp_dt(confirmed_at + timedelta(minutes=rng.randint(20, 90)), confirmed_at, resolved_dt)
            updated_at = completed_at
        elif desired_status == AllocationStatus.EXPIRED.value:
            updated_at = expires_at
        elif desired_status in {AllocationStatus.REJECTED.value, AllocationStatus.CANCELLED.value}:
            updated_at = clamp_dt(alloc_at + timedelta(minutes=rng.randint(4, 15)), alloc_at, scenario_ts)

        dist_preview = haversine_km(
            plat, plon, float(chosen_h["latitude"]), float(chosen_h["longitude"])
        )
        rec, dist, eta = emit_allocation_record(
            em=em,
            hospital=chosen_h,
            resource=chosen_res,
            status=desired_status,
            alloc_at=alloc_at,
            expires_at=expires_at,
            confirmed_at=confirmed_at,
            completed_at=completed_at,
            updated_at=updated_at,
            rationale=(
                f"Matched {chosen_h['code']} ({chosen_h['city']}) on distance ({dist_preview:.1f} km), "
                f"specialty {em['required_specialty']}, and scenario {primary_res_type} availability."
            ),
            priority_score=rng.uniform(70, 99),
        )

        responder = rng.choice(hospital_responders[chosen_h["id"]])
        if desired_status in {AllocationStatus.CONFIRMED.value, AllocationStatus.EN_ROUTE.value, AllocationStatus.ARRIVED.value, AllocationStatus.COMPLETED.value}:
            is_cond = rng.random() < 0.18
            if is_cond:
                reason, cond = rng.choice(CONDITIONAL_NOTES)
                decision = HospitalResponseDecision.CONDITIONAL.value
                dec_action = "allocation.conditionally_accepted"
            else:
                reason, cond = rng.choice(ACCEPT_NOTES), ""
                decision = HospitalResponseDecision.ACCEPTED.value
                dec_action = "allocation.accepted"

            hospital_responses.append(
                {
                    "id": det_uuid(f"hresp:{len(hospital_responses) + 1:04d}"),
                    "allocation_id": rec["id"],
                    "hospital_id": chosen_h["id"],
                    "responded_by_user_id": responder["id"],
                    "decision": decision,
                    "reason": reason,
                    "conditions": cond,
                    "confirmed_eta_minutes": eta,
                    "responded_at": iso(confirmed_at),
                    "created_at": iso(confirmed_at),
                    "updated_at": iso(confirmed_at),
                }
            )
            queue_audit(
                action=dec_action,
                entity_type="allocation",
                entity_id=rec["id"],
                emergency_id=em_id,
                created_at=confirmed_at,
                actor_type=AuditActorType.USER.value,
                actor_user_id=responder["id"],
                previous_state={"status": AllocationStatus.RESERVED.value},
                new_state={"status": AllocationStatus.CONFIRMED.value, "decision": decision},
            )
            if desired_status == AllocationStatus.COMPLETED.value:
                queue_audit(
                    action="allocation.completed",
                    entity_type="allocation",
                    entity_id=rec["id"],
                    emergency_id=em_id,
                    created_at=completed_at,
                    actor_type=AuditActorType.USER.value,
                    actor_user_id=responder["id"],
                    previous_state={"status": AllocationStatus.ARRIVED.value},
                    new_state={"status": AllocationStatus.COMPLETED.value},
                )
        elif desired_status == AllocationStatus.REJECTED.value:
            hospital_responses.append(
                {
                    "id": det_uuid(f"hresp:{len(hospital_responses) + 1:04d}"),
                    "allocation_id": rec["id"],
                    "hospital_id": chosen_h["id"],
                    "responded_by_user_id": responder["id"],
                    "decision": HospitalResponseDecision.REJECTED.value,
                    "reason": rng.choice(REJECT_REASONS),
                    "conditions": "",
                    "confirmed_eta_minutes": "",
                    "responded_at": iso(updated_at),
                    "created_at": iso(updated_at),
                    "updated_at": iso(updated_at),
                }
            )
            queue_audit(
                action="allocation.rejected",
                entity_type="allocation",
                entity_id=rec["id"],
                emergency_id=em_id,
                created_at=updated_at,
                actor_type=AuditActorType.USER.value,
                actor_user_id=responder["id"],
                previous_state={"status": AllocationStatus.RESERVED.value},
                new_state={"status": AllocationStatus.REJECTED.value},
            )
            queue_audit(
                action="resource.released",
                entity_type="hospital_resource",
                entity_id=chosen_res["id"],
                emergency_id=em_id,
                created_at=updated_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_manager",
                metadata_json={"quantity": 1, "reason": "hospital_rejected"},
            )
        elif desired_status == AllocationStatus.EXPIRED.value:
            queue_audit(
                action="allocation.expired",
                entity_type="allocation",
                entity_id=rec["id"],
                emergency_id=em_id,
                created_at=expires_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_expiry_worker",
                previous_state={"status": AllocationStatus.RESERVED.value},
                new_state={"status": AllocationStatus.EXPIRED.value},
            )
            queue_audit(
                action="resource.released",
                entity_type="hospital_resource",
                entity_id=chosen_res["id"],
                emergency_id=em_id,
                created_at=expires_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_expiry_worker",
                metadata_json={"quantity": 1, "reason": "reservation_expired"},
            )
        elif desired_status == AllocationStatus.CANCELLED.value:
            queue_audit(
                action="allocation.cancelled",
                entity_type="allocation",
                entity_id=rec["id"],
                emergency_id=em_id,
                created_at=updated_at,
                actor_type=AuditActorType.USER.value,
                actor_user_id=em["reported_by_user_id"],
                previous_state={"status": AllocationStatus.RESERVED.value},
                new_state={"status": AllocationStatus.CANCELLED.value},
            )
            queue_audit(
                action="resource.released",
                entity_type="hospital_resource",
                entity_id=chosen_res["id"],
                emergency_id=em_id,
                created_at=updated_at,
                actor_type=AuditActorType.SYSTEM.value,
                actor_label="reservation_manager",
                metadata_json={"quantity": 1, "reason": "allocation_cancelled"},
            )

    # Top up to exact 300 allocations with audited expired historical records
    for em in shuffled_ems:
        if len(allocations) >= 300:
            break
        em_id = em["id"]
        if em_id in used_active_emergencies:
            continue
        plat, plon = float(em["pickup_latitude"]), float(em["pickup_longitude"])
        ch = min(
            accepting_hospitals,
            key=lambda h: haversine_km(plat, plon, float(h["latitude"]), float(h["longitude"])),
        )
        primary_res_type = ResourceType.ICU_BED.value if em["needs_icu"] == "true" else ResourceType.GENERAL_BED.value
        res = resource_index[(ch["id"], primary_res_type)]
        reported_dt = datetime.fromisoformat(em["reported_at"])
        alloc_at = clamp_dt(reported_dt + timedelta(minutes=5), reported_dt, scenario_ts - timedelta(minutes=20))
        expires_at = clamp_dt(alloc_at + timedelta(minutes=15), alloc_at + timedelta(minutes=1), scenario_ts - timedelta(minutes=2))
        rec, _d, _e = emit_allocation_record(
            em=em,
            hospital=ch,
            resource=res,
            status=AllocationStatus.EXPIRED.value,
            alloc_at=alloc_at,
            expires_at=expires_at,
            confirmed_at=None,
            completed_at=None,
            updated_at=expires_at,
            rationale="Historical expired reservation record for AI evaluation.",
            priority_score=rng.uniform(60, 82),
        )
        queue_audit(
            action="allocation.expired",
            entity_type="allocation",
            entity_id=rec["id"],
            emergency_id=em_id,
            created_at=expires_at,
            actor_type=AuditActorType.SYSTEM.value,
            actor_label="reservation_expiry_worker",
            previous_state={"status": AllocationStatus.RESERVED.value},
            new_state={"status": AllocationStatus.EXPIRED.value},
        )
        queue_audit(
            action="resource.released",
            entity_type="hospital_resource",
            entity_id=res["id"],
            emergency_id=em_id,
            created_at=expires_at,
            actor_type=AuditActorType.SYSTEM.value,
            actor_label="reservation_expiry_worker",
            metadata_json={"quantity": 1, "reason": "reservation_expired"},
        )

    # Sort audit logs chronologically (strict append-only event stream)
    audit_events.sort(key=lambda e: (e["_sort_ts"], e["action"], e["entity_id"]))
    audit_logs: list[dict] = []
    for seq, ev in enumerate(audit_events, start=1):
        ev.pop("_sort_ts")
        audit_logs.append(
            {
                "id": det_uuid(f"audit:{seq:05d}:{ev['action']}:{ev['entity_id']}"),
                "actor_user_id": ev["actor_user_id"],
                "actor_type": ev["actor_type"],
                "actor_label": ev["actor_label"],
                "action": ev["action"],
                "entity_type": ev["entity_type"],
                "entity_id": ev["entity_id"],
                "emergency_id": ev["emergency_id"],
                "previous_state": ev["previous_state"],
                "new_state": ev["new_state"],
                "metadata_json": ev["metadata_json"],
                "ip_address": ev["ip_address"],
                "request_id": f"req-{det_uuid(f'req:{seq:05d}')[:8]}",
                "created_at": ev["created_at"],
            }
        )

    # ------------------------------------------------------------------
    # PROPOSED SCHEMA: HOSPITAL STAFF (strictly consistent is_on_duty!)
    # ------------------------------------------------------------------
    staff_roles = [
        ("doctor", "General Medicine"),
        ("nurse", "Emergency Nursing"),
        ("emergency_physician", "Emergency Medicine"),
        ("surgeon", "Trauma Surgery"),
        ("anaesthesiologist", "Anaesthesiology"),
        ("icu_specialist", "Critical Care / ICU"),
        ("paramedic", "Pre-Hospital EMS"),
    ]
    shifts = ["morning", "afternoon", "night"]
    day_start = scenario_ts.replace(hour=0, minute=0, second=0, microsecond=0)
    hour = scenario_ts.hour
    if 6 <= hour < 14:
        shift_windows = {
            "morning": (day_start + timedelta(hours=6), day_start + timedelta(hours=14)),
            "afternoon": (day_start + timedelta(hours=14), day_start + timedelta(hours=22)),
            "night": (day_start + timedelta(hours=22), day_start + timedelta(hours=30)),
        }
        active_shift = "morning"
    elif 14 <= hour < 22:
        shift_windows = {
            "morning": (day_start + timedelta(hours=6), day_start + timedelta(hours=14)),
            "afternoon": (day_start + timedelta(hours=14), day_start + timedelta(hours=22)),
            "night": (day_start + timedelta(hours=22), day_start + timedelta(hours=30)),
        }
        active_shift = "afternoon"
    elif hour >= 22:
        shift_windows = {
            "morning": (day_start + timedelta(hours=6), day_start + timedelta(hours=14)),
            "afternoon": (day_start + timedelta(hours=14), day_start + timedelta(hours=22)),
            "night": (day_start + timedelta(hours=22), day_start + timedelta(hours=30)),
        }
        active_shift = "night"
    else:
        shift_windows = {
            "morning": (day_start + timedelta(hours=6), day_start + timedelta(hours=14)),
            "afternoon": (day_start + timedelta(hours=14), day_start + timedelta(hours=22)),
            "night": (day_start - timedelta(hours=2), day_start + timedelta(hours=6)),
        }
        active_shift = "night"
    inactive_shifts = [s for s in shifts if s != active_shift]

    avail_statuses = [
        ("available", 0.55),
        ("on_duty_busy", 0.25),
        ("on_call", 0.12),
        ("off_shift", 0.08),
    ]
    hospital_staff: list[dict] = []
    staff_seq = 0
    for h in hospitals:
        code = h["code"]
        h_uuid = h["id"]
        linked_users = hospital_responders[h_uuid]
        for role_idx, (role_name, dept) in enumerate(staff_roles):
            count = 2 if (h["trauma_level"] == 1 and role_name in {"nurse", "emergency_physician"}) else 1
            for k in range(count):
                staff_seq += 1
                linked_uid = linked_users[1]["id"] if (role_name == "doctor" and k == 0) else ""
                avail_status = weighted_choice(rng, avail_statuses)
                # Strict semantic consistency:
                #   available / on_duty_busy -> is_on_duty=True  and active shift covers scenario_ts
                #   on_call                  -> is_on_duty=False and shift covers scenario_ts (conditional/weighted)
                #   off_shift                -> is_on_duty=False and strictly outside active shift window
                is_on_duty = avail_status in {"available", "on_duty_busy"}
                if avail_status == "off_shift":
                    shift_name = inactive_shifts[(staff_seq + role_idx) % len(inactive_shifts)]
                else:
                    shift_name = active_shift
                shift_start_at, shift_end_at = shift_windows[shift_name]
                checked_at = scenario_ts - timedelta(minutes=rng.randint(5, 60))
                hospital_staff.append(
                    {
                        "id": det_uuid(f"staff:{staff_seq:04d}"),
                        "employee_code": f"STF-{code}-{staff_seq:04d}",
                        "hospital_code": code,
                        "hospital_uuid": h_uuid,
                        "user_id": linked_uid,
                        "full_name": rand_name(rng),
                        "staff_role": role_name,
                        "department_specialty": dept,
                        "shift": shift_name,
                        "shift_start_at": iso(shift_start_at),
                        "shift_end_at": iso(shift_end_at),
                        "availability_status": avail_status,
                        "license_number": f"MED-{code}-{10000 + staff_seq}",
                        "is_on_duty": bool_str(is_on_duty),
                        "last_checked_at": iso(checked_at),
                        "created_at": h["created_at"],
                        "updated_at": iso(checked_at),
                    }
                )

    # ------------------------------------------------------------------
    # WRITE ALL OUTPUT FILES
    # ------------------------------------------------------------------
    write_csv(IMPORT_DIR / "hospitals.csv", list(hospitals[0].keys()), hospitals)
    write_csv(IMPORT_DIR / "hospital_resources.csv", list(resources[0].keys()), resources)
    write_csv(IMPORT_DIR / "users.csv", list(users[0].keys()), users)
    write_csv(IMPORT_DIR / "patients.csv", list(patients[0].keys()), patients)
    write_csv(IMPORT_DIR / "ambulances.csv", list(ambulances[0].keys()), ambulances)
    write_csv(IMPORT_DIR / "emergencies.csv", list(emergencies[0].keys()), emergencies)
    write_csv(IMPORT_DIR / "allocations.csv", list(allocations[0].keys()), allocations)
    write_csv(IMPORT_DIR / "hospital_responses.csv", list(hospital_responses[0].keys()), hospital_responses)
    write_csv(IMPORT_DIR / "audit_logs.csv", list(audit_logs[0].keys()), audit_logs)

    write_csv(PROPOSED_DIR / "hospital_staff.csv", list(hospital_staff[0].keys()), hospital_staff)

    hospital_id_mapping = [
        {"hospital_code": h["code"], "hospital_uuid": h["id"], "hospital_name": h["name"]}
        for h in hospitals
    ]
    write_csv(
        INTEGRATION_DIR / "hospital_id_mapping.csv",
        ["hospital_code", "hospital_uuid", "hospital_name"],
        hospital_id_mapping,
    )
    lookup = {h["code"]: (h["id"], h["name"]) for h in hospitals}
    forecast_counts = build_forecast_mappings(pred_dir, lookup)

    scenario_meta = {
        "scenario_timestamp_utc": iso(scenario_ts),
        "seed": args.seed,
        "is_synthetic": True,
        "description": "Synthetic June 2025 operational scenario (NOT live hospital data).",
        "forecast_timestamps_preserved": True,
    }
    (OUT_DIR / "scenario_metadata.json").write_text(
        json.dumps(scenario_meta, indent=2), encoding="utf-8"
    )

    print(f"Generated MediFlow synthetic scenario (timestamp={iso(scenario_ts)}, seed={args.seed}):")
    for label, count in [
        ("import_ready/hospitals.csv", len(hospitals)),
        ("import_ready/hospital_resources.csv", len(resources)),
        ("import_ready/users.csv", len(users)),
        ("import_ready/patients.csv", len(patients)),
        ("import_ready/ambulances.csv", len(ambulances)),
        ("import_ready/emergencies.csv", len(emergencies)),
        ("import_ready/allocations.csv", len(allocations)),
        ("import_ready/hospital_responses.csv", len(hospital_responses)),
        ("import_ready/audit_logs.csv", len(audit_logs)),
        ("proposed_schema/hospital_staff.csv", len(hospital_staff)),
        ("integration/hospital_id_mapping.csv", len(hospital_id_mapping)),
    ]:
        print(f"  {label}: {count}")
    for fname, count in forecast_counts.items():
        print(f"  integration/{fname}: {count}")


if __name__ == "__main__":
    main()
