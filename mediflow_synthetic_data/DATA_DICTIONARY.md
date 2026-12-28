# MediFlow AI – Synthetic Dataset Dictionary

> **IMPORTANT:** All datasets in this pack represent a **synthetic June 2025 operational scenario** (`2025-06-30T06:00:00+00:00`, `SEED = 42`). All records are **100% fictional** and must **never** be described or used as actual live hospital data.

---

## 1. Reproducible Scenario Generation

Default anchor matches Member 1's historical forecast window (`2025-05-31 00:00 UTC` → `2025-06-29 20:00 UTC`):

```powershell
# Default June 2025 synthetic scenario
.\backend\venv\Scripts\python.exe mediflow_synthetic_data\generate_mediflow_data.py

# Optional custom scenario timestamp (Member 1 forecast timestamps remain unchanged!)
.\backend\venv\Scripts\python.exe mediflow_synthetic_data\generate_mediflow_data.py `
  --scenario-timestamp 2025-07-01T12:00:00+00:00 --seed 42
```

Every operational timestamp (`created_at`, `updated_at`, `last_verified_at`, `last_location_at`, `last_checked_at`, `reported_at`, `resolved_at`, `allocated_at`, `confirmed_at`, `completed_at`, `responded_at`) is strictly `<= scenario_timestamp_utc`. Active `pending`/`reserved` allocation `reservation_expires_at` values are `> scenario_timestamp_utc`; `expired` allocation TTLs are `<= scenario_timestamp_utc`. Active anchor metadata is saved in `scenario_metadata.json`.

---

## 2. Import-Ready Datasets (`import_ready/`)

Verified **1:1** against both `backend/app/models/` and `alembic/versions/5f7f9376004a_initial_mediflow_schema.py` (see `validation/schema_comparison_report.md`).

**Safe FK import order:**

| Order | File | Rows | Key Notes |
| :---: | --- | ---: | --- |
| 1 | `hospitals.csv` | **50** | `code = H001`–`H050`, deterministic UUIDs, coordinates, trauma level (1–4), specialties JSON |
| 2 | `patients.csv` | **500** | Includes **50** unidentified emergency patients (nullable identity, `sex = unknown`) |
| 3 | `hospital_resources.csv` | **550** | 50 hospitals × 11 `ResourceType` values; **synthetic scenario inventory** (NOT ML forecasts). `reserved_quantity` matches active held allocations |
| 4 | `users.csv` | **280** | Synthetic profiles with synthetic `auth_user_id` (**no passwords**; see `SUPABASE_AUTH_COMPATIBILITY.md`) |
| 5 | `ambulances.csv` | **150** | 3 per hospital, equipment flags, GPS timestamps `<= scenario_timestamp_utc` |
| 6 | `emergencies.csv` | **500** | 7 scenarios, `severity`, `status`, coordinates, `required_specialty`, `required_resources` JSON, ICU/vent/O2 flags |
| 7 | `allocations.csv` | **300** | Respects `uq_allocations_active_per_emergency`, TTL consistency, Haversine distance, ETA, `revalidation_version` |
| 8 | `hospital_responses.csv` | **214** | `accepted` (**133**), `conditional` (**31**), `rejected` (**50**) |
| 9 | `audit_logs.csv` | **2,517** | Chronologically ordered, append-only (no `updated_at`), full lifecycle coverage across all 50 hospitals, 550 resources, 500 emergencies, 300 allocations, and 214 responses |

### Complete Audit Event Coverage (`audit_logs.csv` — 2,517 rows)
- `hospital.registered`: **50** (100% of hospitals)
- `resource.updated`: **550** (100% of resources)
- `emergency.created`: **500** (100% of emergencies)
- `emergency.status_updated`: **434** (100% of progressed emergencies)
- `allocation.created`: **300** (100% of allocations)
- `resource.reserved`: **273** (100% of non-`pending` allocations)
- `allocation.accepted`: **133** · `allocation.conditionally_accepted`: **31** · `allocation.rejected`: **50** (100% of hospital responses)
- `allocation.completed`: **76** · `allocation.cancelled`: **17** · `allocation.expired`: **18**
- `resource.released`: **85** (50 rejected + 17 cancelled + 18 expired = 100%)

---

## 3. `hospital_staff` Dataset (`proposed_schema/` — Migration `8c2d9a41e7f0` Not Yet Executed)

- `hospital_staff.csv` (**374** rows) — Includes timezone-aware `shift_start_at` and `shift_end_at` (`shift_end_at > shift_start_at`), strictly consistent `is_on_duty` ↔ `availability_status`, unique `employee_code` / `license_number` / non-null `user_id`, and corrected readiness semantics (`available` immediate, `on_duty_busy` reduced, `on_call` conditional/weighted without `is_on_duty=true` exclusion, `off_shift` unavailable outside shift window). See `proposed_schema/hospital_staff_schema.md`.
- Note: Existing `ambulances.assigned_paramedic_id -> users.id` is unchanged; roster paramedics with login accounts link via `hospital_staff.user_id`.

---

## 4. Historical ML Forecast Mappings (`integration/`)

Original Member 1 forecast timestamps (`2025-05-31 00:00:00+00:00` → `2025-06-29 20:00:00+00:00`) are **preserved unchanged** and tagged `data_category = ml_forecast_output`:

- `hospital_id_mapping.csv` (**50** rows): `hospital_code,hospital_uuid,hospital_name`
- `general_beds_forecast_mapping.csv` (**35,850** rows)
- `icu_beds_forecast_mapping.csv` (**35,850** rows)
- `emergency_demand_forecast_mapping.csv` (**35,850** rows)
