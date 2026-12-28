# Schema Verification Report: CSV vs SQLAlchemy Models vs Initial Migration

- **Scenario timestamp:** `2025-06-30T06:00:00+00:00` (synthetic June 2025 scenario — NOT live data)
- **Migration checked:** `alembic/versions/5f7f9376004a_initial_mediflow_schema.py`

| Table | CSV Cols | Model Cols | Migration Cols | Missing | Extra | Type Errors | Null Errors | Defaulted Not-Null Cols | Status |
| --- | ---: | ---: | ---: | --- | --- | ---: | ---: | --- | :---: |
| `hospitals` | 19 | 19 | 19 | none | none | 0 | 0 | `operational_status`, `is_accepting_emergencies`, `id`, `created_at`, `updated_at` | **PASS** |
| `hospital_resources` | 11 | 11 | 11 | none | none | 0 | 0 | `total_quantity`, `available_quantity`, `reserved_quantity`, `version`, `id`, `created_at`, `updated_at` | **PASS** |
| `users` | 10 | 10 | 10 | none | none | 0 | 0 | `is_active`, `id`, `created_at`, `updated_at` | **PASS** |
| `patients` | 15 | 15 | 15 | none | none | 0 | 0 | `sex`, `id`, `created_at`, `updated_at` | **PASS** |
| `ambulances` | 15 | 15 | 15 | none | none | 0 | 0 | `ambulance_type`, `status`, `has_ventilator`, `has_oxygen`, `has_defibrillator`, `id`, `created_at`, `updated_at` | **PASS** |
| `emergencies` | 20 | 20 | 20 | none | none | 0 | 0 | `status`, `needs_icu`, `needs_ventilator`, `needs_oxygen`, `reported_at`, `id`, `created_at`, `updated_at` | **PASS** |
| `allocations` | 20 | 20 | 20 | none | none | 0 | 0 | `quantity_allocated`, `status`, `allocated_at`, `id`, `created_at`, `updated_at` | **PASS** |
| `hospital_responses` | 11 | 11 | 11 | none | none | 0 | 0 | `responded_at`, `id`, `created_at`, `updated_at` | **PASS** |
| `audit_logs` | 14 | 14 | 14 | none | none | 0 | 0 | `actor_type`, `created_at`, `id` | **PASS** |
