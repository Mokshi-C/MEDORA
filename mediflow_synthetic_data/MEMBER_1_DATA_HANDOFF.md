# Member 1 Data Handoff Package – MediFlow AI

This document lists exactly which files Member 2 is handing off so Member 1 can connect the **multi-agent AI coordination engine** cleanly to the backend and Supabase schema.

---

## 1. Files to Send to Member 1

| # | Category | File(s) | Data Type |
| --- | --- | --- | --- |
| 1 | Hospital master & ID map | `import_ready/hospitals.csv` + `integration/hospital_id_mapping.csv` | Synthetic operational master (`H001`–`H050` ↔ UUID) |
| 2 | Hospital resource availability | `import_ready/hospital_resources.csv` | Synthetic **live** inventory snapshot |
| 3 | Hospital staff availability | `proposed_schema/hospital_staff.csv` + `proposed_schema/hospital_staff_schema.md` | Proposed schema (not yet in DB) |
| 4 | Emergencies & patients | `import_ready/emergencies.csv` + `import_ready/patients.csv` | Synthetic historical/active cases |
| 5 | Ambulance fleet & GPS | `import_ready/ambulances.csv` | Synthetic live fleet snapshot |
| 6 | Data dictionary & enums | `DATA_DICTIONARY.md` | Schema & enum source of truth |
| 7 | API contract | `backend/API_CONTRACT.md` | REST endpoints, payloads & error codes |
| 8 | Forecast mapping references | `integration/*_forecast_mapping.csv` | ML forecast outputs (`ml_forecast_output`) |

*(Optional for evaluation/re-allocation benchmarking: `import_ready/allocations.csv`, `import_ready/hospital_responses.csv`, `import_ready/audit_logs.csv`.)*

---

## 2. How to Separate Operational Data vs Historical vs Forecasts

| Layer | Files | Purpose | Rule |
| --- | --- | --- | --- |
| **Synthetic Scenario Snapshot (June 2025)** | `hospitals.csv`, `hospital_resources.csv`, `ambulances.csv`, `hospital_staff.csv` | Simulated operational readiness & hard constraints (**NOT live hospital data**) | Never overwrite with `predicted` values |
| **Synthetic Case & Historical Records** | `patients.csv`, `emergencies.csv`, `allocations.csv`, `hospital_responses.csv`, `audit_logs.csv` | Incoming emergencies, outcomes, rejection rates, full append-only audit trail (`2,517` rows) | Use for dispatch simulation & agent auditing |
| **ML Forecast Outputs** | `*_forecast_mapping.csv` | Short-horizon predicted bed availability & ED demand (original historical timestamps preserved) | Use as **soft scoring / surge risk signals**, never as ground-truth live bed counts |

---

## 3. Agent-by-Agent Usage Guide

### A. Hospital Intelligence Agent
- **Inputs:** `hospitals.csv`, `hospital_resources.csv`, `hospital_staff.csv` (proposed), `hospital_id_mapping.csv`, and `*_forecast_mapping.csv`.
- **Hard gates:**
  - `is_accepting_emergencies == true` and `operational_status` not in `{offline, maintenance, diverting}`.
  - Matching `required_specialty` in `hospitals.specialties`.
  - Live `available_quantity >= requested` for required resource types (use `version` for optimistic revalidation).
- **Soft scoring:** Combine live headroom with Member 1's predicted 3-hour `general_beds`, `icu_beds`, and `emergency_demand` forecasts (`data_category = ml_forecast_output`) to penalize hospitals trending toward surge.
- **API endpoints:** `GET /api/v1/hospitals`, `GET /api/v1/resources/hospitals/{hospital_id}`.

### B. Emergency Intelligence Agent
- **Inputs:** `emergencies.csv`, `patients.csv`.
- **Usage:** Read `severity`, `emergency_type`, `required_specialty`, `required_resources`, `needs_icu`, `needs_ventilator`, `needs_oxygen`, pickup coordinates, and patient risk context (`allergies`, `medical_conditions`, `current_medications`, handling nullable fields for unidentified patients).
- **API endpoints:** `GET /api/v1/emergencies?severity=critical&status=reported`, `PATCH /api/v1/emergencies/{emergency_id}/status`.

### C. Intelligent Dispatch Agent
- **Inputs:** `ambulances.csv`, `emergencies.csv`, `hospitals.csv`.
- **Usage:** Filter `status == available`, verify onboard equipment (`has_ventilator`, `has_oxygen`, `has_defibrillator`, `ambulance_type`) matches emergency acuity, compute distance/ETA from `(current_latitude, current_longitude)` to pickup and then to hospital.
- **API endpoints:** `GET /api/v1/ambulances?status=available`, `PATCH /api/v1/ambulances/{ambulance_id}/status`, `PATCH /api/v1/ambulances/{ambulance_id}/location`.

### D. Resource Optimization Engine
- **Inputs:** Live `hospital_resources.csv` (specifically `available_quantity`, `reserved_quantity`, `version`), ranked candidates from Hospital Intelligence Agent, and ML demand forecasts.
- **Transaction protocol:**
  1. Read `version` via `GET /api/v1/resources/hospitals/{hospital_id}`.
  2. Call `POST /api/v1/allocations` with `reserve_resource: true`, `expected_resource_version: <version>`, `priority_score`, `distance_km`, `estimated_eta_minutes`, `rationale`, and `audit: {"actor_type": "ai_agent", "actor_label": "allocation_agent"}`.
  3. On `409 version_mismatch` or `409 insufficient_resource`, re-fetch live inventory and advance to the next candidate hospital.
  4. On hospital rejection (`POST /api/v1/allocations/{allocation_id}/decision` with `decision: "rejected"`), the backend atomically releases reserved inventory and returns the emergency to `status: "allocating"` for automatic re-allocation.

---

## 4. Important Integration Note
Member 1's prediction CSVs (`H001`–`H050`) cover `2025-05-31 00:00 UTC` → `2025-06-29 20:00 UTC`. The synthetic operational snapshot is anchored immediately after at `2025-06-30 06:00 UTC`. Use `integration/hospital_id_mapping.csv` to translate `H001`–`H050` into backend UUIDs on every API call.
