# MEDORA — Live Supabase PostgreSQL Read-Only Schema Audit

- **Audit Timestamp (UTC):** `2026-12-29T17:19:26.695700+00:00`
- **Mode:** 100% READ-ONLY (`SET TRANSACTION READ ONLY`, zero DDL/DML, zero `alembic upgrade`, zero `setup()`)
- **Connection Status:** `SUCCESS` (`SELECT 1` = `1`)
- **PostgreSQL Version:** `17.12`
- **Dialect / Driver:** `postgresql+pg8000` (SSL CA verified via `backend/certificates/prod-ca-2021.crt`)
- **Public Tables Found:** `11`
- **Current Live `alembic_version`:** `['8c2d9a41e7f0']`
- **Credentials Exposed:** None

---

## 1. Executive Summary

- **Ready for Phase 3?** **YES — with explicit approval required before executing any DDL.**
- All **10 existing domain tables** match Member 2's SQLAlchemy models **1-to-1** with zero missing columns, zero extra columns, zero nullability mismatches, zero missing indexes, and zero missing check constraints.
- The only string differences reported by the automated inspector were PostgreSQL `TIMESTAMP` (from `DateTime(timezone=True)`) vs SQLAlchemy generic `DATETIME` representation — no actual type conflict.
- The database currently contains **5,435 domain rows** (+ 1 `alembic_version` row) across the 10 existing tables — all preserved untouched.
- **None** of the 3 proposed AI persistence tables (`ai_executions`, `ai_hospital_forecasts`, `replanning_events`) exist yet.
- **None** of the LangGraph checkpoint tables (`lg_checkpoints`, `lg_checkpoint_writes`, `checkpoints`, `checkpoint_writes`) exist yet.
- Migration `9d4f7c2b1e08_add_ai_engine_persistence_tables.py` chains cleanly from the live revision `8c2d9a41e7f0` and is **purely additive** (zero `ALTER`/`DROP` on any existing table).

---

## 2. Existing Table Inventory & Row Counts

| Table | Rows | Columns | PK | FKs | Unique Constraints | Check Constraints | Indexes |
|---|---:|---:|---|---:|---:|---:|---:|
| `alembic_version` | 1 | 1 | `version_num` | 0 | 0 | 0 | 0 |
| `allocations` | 300 | 20 | `id` | 5 | 0 | 5 | 8 |
| `ambulances` | 150 | 15 | `id` | 2 | 1 | 4 | 5 |
| `audit_logs` | 2,517 | 14 | `id` | 2 | 0 | 1 | 8 |
| `emergencies` | 500 | 20 | `id` | 2 | 0 | 4 | 7 |
| `hospital_resources` | 550 | 11 | `id` | 1 | 1 | 6 | 4 |
| `hospital_responses` | 214 | 11 | `id` | 3 | 0 | 2 | 5 |
| `hospital_staff` | 374 | 16 | `id` | 2 | 3 | 5 | 8 |
| `hospitals` | 50 | 19 | `id` | 0 | 1 | 4 | 6 |
| `patients` | 500 | 15 | `id` | 0 | 1 | 2 | 1 |
| `users` | 280 | 10 | `id` | 1 | 0 | 1 | 4 |

---

## 3. Alembic Migration Chain Comparison

| Migration File | Revision | Down Revision | Status vs Live Supabase | Tables Created |
|---|---|---|---|---|
| `5f7f9376004a_initial_mediflow_schema.py` | `5f7f9376004a` | `None` | **APPLIED (Ancestor)** | `hospitals`, `patients`, `hospital_resources`, `users`, `ambulances`, `emergencies`, `allocations`, `audit_logs`, `hospital_responses` |
| `8c2d9a41e7f0_add_hospital_staff_table.py` | `8c2d9a41e7f0` | `5f7f9376004a` | **APPLIED (Live Head)** | `hospital_staff` |
| `9d4f7c2b1e08_add_ai_engine_persistence_tables.py` | `9d4f7c2b1e08` | `8c2d9a41e7f0` | **PENDING (Prepared, NOT executed)** | `ai_executions`, `ai_hospital_forecasts`, `replanning_events` |

---

## 4. Live Schema vs SQLAlchemy Model Comparison

- **In live DB only (excluding `alembic_version`):** `[]`
- **In SQLAlchemy models only (missing from live DB):** `['ai_executions', 'ai_hospital_forecasts', 'replanning_events']`
- **AI persistence tables already present:** `[]`
- **AI persistence tables missing:** `['ai_executions', 'ai_hospital_forecasts', 'replanning_events']`
- **LangGraph checkpoint tables present:** `[]`

### Per-Table Structural Diff (10 Shared Domain Tables)

| Table | Extra Live Cols | Missing Live Cols | Nullability Diffs | Index Diffs | Check Diffs | Verdict |
|---|---|---|---|---|---|---|
| `allocations` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `ambulances` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `audit_logs` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `emergencies` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `hospital_resources` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `hospital_responses` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `hospital_staff` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `hospitals` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `patients` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |
| `users` | 0 | 0 | 0 | 0 | 0 | EXACT MATCH (PG `TIMESTAMP` == SA `DATETIME`) |

---

## 5. Detailed Live Schema (All 11 Public Tables)

### `alembic_version` (1 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `version_num` | `VARCHAR(32)` | `False` | — |
- **PK:** `alembic_version_pkc` (`version_num`)

### `allocations` (300 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `emergency_id` | `UUID` | `False` | — |
| `hospital_id` | `UUID` | `False` | — |
| `resource_id` | `UUID` | `True` | — |
| `ambulance_id` | `UUID` | `True` | — |
| `created_by_user_id` | `UUID` | `True` | — |
| `quantity_allocated` | `INTEGER` | `False` | `1` |
| `status` | `VARCHAR(9)` | `False` | `'pending'::character varying` |
| `priority_score` | `NUMERIC(6, 3)` | `True` | — |
| `distance_km` | `NUMERIC(8, 2)` | `True` | — |
| `estimated_eta_minutes` | `INTEGER` | `True` | — |
| `rationale` | `TEXT` | `True` | — |
| `revalidation_version` | `INTEGER` | `True` | — |
| `revalidated_at` | `TIMESTAMP` | `True` | — |
| `reservation_expires_at` | `TIMESTAMP` | `True` | — |
| `allocated_at` | `TIMESTAMP` | `False` | `now()` |
| `confirmed_at` | `TIMESTAMP` | `True` | — |
| `completed_at` | `TIMESTAMP` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_allocations` (`id`)
- **FKs:**
  - `fk_allocations_ambulance_id_ambulances`: `['ambulance_id']` → `ambulances.['id']` (`ondelete=SET NULL`)
  - `fk_allocations_created_by_user_id_users`: `['created_by_user_id']` → `users.['id']` (`ondelete=SET NULL`)
  - `fk_allocations_emergency_id_emergencies`: `['emergency_id']` → `emergencies.['id']` (`ondelete=RESTRICT`)
  - `fk_allocations_hospital_id_hospitals`: `['hospital_id']` → `hospitals.['id']` (`ondelete=RESTRICT`)
  - `fk_allocations_resource_id_hospital_resources`: `['resource_id']` → `hospital_resources.['id']` (`ondelete=RESTRICT`)
- **Check Constraints:** `ck_allocations_distance_non_negative`, `ck_allocations_eta_non_negative`, `ck_allocations_quantity_positive`, `ck_allocations_revalidation_version_positive`, `ck_allocations_status`
- **Indexes:** `ix_allocations_ambulance_id` (unique=False), `ix_allocations_emergency_id` (unique=False), `ix_allocations_hospital_id` (unique=False), `ix_allocations_hospital_status` (unique=False), `ix_allocations_reservation_expiry` (unique=False), `ix_allocations_resource_id` (unique=False), `ix_allocations_status` (unique=False), `uq_allocations_active_per_emergency` (unique=True)

### `ambulances` (150 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `vehicle_number` | `VARCHAR(50)` | `False` | — |
| `call_sign` | `VARCHAR(50)` | `True` | — |
| `home_hospital_id` | `UUID` | `True` | — |
| `assigned_paramedic_id` | `UUID` | `True` | — |
| `ambulance_type` | `VARCHAR(8)` | `False` | `'basic'::character varying` |
| `status` | `VARCHAR(19)` | `False` | `'available'::character varying` |
| `has_ventilator` | `BOOLEAN` | `False` | `false` |
| `has_oxygen` | `BOOLEAN` | `False` | `true` |
| `has_defibrillator` | `BOOLEAN` | `False` | `true` |
| `current_latitude` | `NUMERIC(9, 6)` | `True` | — |
| `current_longitude` | `NUMERIC(9, 6)` | `True` | — |
| `last_location_at` | `TIMESTAMP` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_ambulances` (`id`)
- **FKs:**
  - `fk_ambulances_assigned_paramedic_id_users`: `['assigned_paramedic_id']` → `users.['id']` (`ondelete=SET NULL`)
  - `fk_ambulances_home_hospital_id_hospitals`: `['home_hospital_id']` → `hospitals.['id']` (`ondelete=SET NULL`)
- **Unique Constraints:** `uq_ambulances_call_sign` (call_sign)
- **Check Constraints:** `ck_ambulances_ambulance_type`, `ck_ambulances_current_latitude_range`, `ck_ambulances_current_longitude_range`, `ck_ambulances_status`
- **Indexes:** `ix_ambulances_assigned_paramedic_id` (unique=False), `ix_ambulances_home_hospital_id` (unique=False), `ix_ambulances_status` (unique=False), `ix_ambulances_vehicle_number` (unique=True), `uq_ambulances_call_sign` (unique=True)

### `audit_logs` (2,517 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `actor_user_id` | `UUID` | `True` | — |
| `actor_type` | `VARCHAR(16)` | `False` | `'system'::character varying` |
| `actor_label` | `VARCHAR(100)` | `True` | — |
| `action` | `VARCHAR(100)` | `False` | — |
| `entity_type` | `VARCHAR(100)` | `False` | — |
| `entity_id` | `UUID` | `True` | — |
| `emergency_id` | `UUID` | `True` | — |
| `previous_state` | `JSONB` | `True` | — |
| `new_state` | `JSONB` | `True` | — |
| `metadata_json` | `JSONB` | `True` | — |
| `ip_address` | `VARCHAR(45)` | `True` | — |
| `request_id` | `VARCHAR(100)` | `True` | — |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
- **PK:** `pk_audit_logs` (`id`)
- **FKs:**
  - `fk_audit_logs_actor_user_id_users`: `['actor_user_id']` → `users.['id']` (`ondelete=SET NULL`)
  - `fk_audit_logs_emergency_id_emergencies`: `['emergency_id']` → `emergencies.['id']` (`ondelete=SET NULL`)
- **Check Constraints:** `ck_audit_logs_actor_type`
- **Indexes:** `ix_audit_logs_action` (unique=False), `ix_audit_logs_actor_user_id` (unique=False), `ix_audit_logs_created_at` (unique=False), `ix_audit_logs_emergency_id` (unique=False), `ix_audit_logs_entity_id` (unique=False), `ix_audit_logs_entity_lookup` (unique=False), `ix_audit_logs_entity_type` (unique=False), `ix_audit_logs_request_id` (unique=False)

### `emergencies` (500 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `case_number` | `VARCHAR(50)` | `False` | — |
| `patient_id` | `UUID` | `True` | — |
| `reported_by_user_id` | `UUID` | `True` | — |
| `emergency_type` | `VARCHAR(100)` | `False` | — |
| `severity` | `VARCHAR(8)` | `False` | — |
| `status` | `VARCHAR(10)` | `False` | `'reported'::character varying` |
| `description` | `TEXT` | `True` | — |
| `pickup_address` | `TEXT` | `True` | — |
| `pickup_latitude` | `NUMERIC(9, 6)` | `False` | — |
| `pickup_longitude` | `NUMERIC(9, 6)` | `False` | — |
| `required_specialty` | `VARCHAR(100)` | `True` | — |
| `required_resources` | `JSONB` | `True` | — |
| `needs_icu` | `BOOLEAN` | `False` | `false` |
| `needs_ventilator` | `BOOLEAN` | `False` | `false` |
| `needs_oxygen` | `BOOLEAN` | `False` | `false` |
| `reported_at` | `TIMESTAMP` | `False` | `now()` |
| `resolved_at` | `TIMESTAMP` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_emergencies` (`id`)
- **FKs:**
  - `fk_emergencies_patient_id_patients`: `['patient_id']` → `patients.['id']` (`ondelete=SET NULL`)
  - `fk_emergencies_reported_by_user_id_users`: `['reported_by_user_id']` → `users.['id']` (`ondelete=SET NULL`)
- **Check Constraints:** `ck_emergencies_pickup_latitude_range`, `ck_emergencies_pickup_longitude_range`, `ck_emergencies_severity`, `ck_emergencies_status`
- **Indexes:** `ix_emergencies_case_number` (unique=True), `ix_emergencies_patient_id` (unique=False), `ix_emergencies_reported_by_user_id` (unique=False), `ix_emergencies_required_specialty` (unique=False), `ix_emergencies_severity` (unique=False), `ix_emergencies_status` (unique=False), `ix_emergencies_status_severity_reported` (unique=False)

### `hospital_resources` (550 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `hospital_id` | `UUID` | `False` | — |
| `resource_type` | `VARCHAR(17)` | `False` | — |
| `total_quantity` | `INTEGER` | `False` | `0` |
| `available_quantity` | `INTEGER` | `False` | `0` |
| `reserved_quantity` | `INTEGER` | `False` | `0` |
| `version` | `INTEGER` | `False` | `1` |
| `notes` | `TEXT` | `True` | — |
| `last_verified_at` | `TIMESTAMP` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_hospital_resources` (`id`)
- **FKs:**
  - `fk_hospital_resources_hospital_id_hospitals`: `['hospital_id']` → `hospitals.['id']` (`ondelete=CASCADE`)
- **Unique Constraints:** `uq_hospital_resources_hospital_resource_type` (hospital_id, resource_type)
- **Check Constraints:** `ck_hospital_resources_available_non_negative`, `ck_hospital_resources_balance_within_total`, `ck_hospital_resources_reserved_non_negative`, `ck_hospital_resources_resource_type`, `ck_hospital_resources_total_non_negative`, `ck_hospital_resources_version_positive`
- **Indexes:** `ix_hospital_resources_hospital_id` (unique=False), `ix_hospital_resources_resource_type` (unique=False), `ix_hospital_resources_type_available` (unique=False), `uq_hospital_resources_hospital_resource_type` (unique=True)

### `hospital_responses` (214 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `allocation_id` | `UUID` | `False` | — |
| `hospital_id` | `UUID` | `False` | — |
| `responded_by_user_id` | `UUID` | `True` | — |
| `decision` | `VARCHAR(11)` | `False` | — |
| `reason` | `TEXT` | `True` | — |
| `conditions` | `TEXT` | `True` | — |
| `confirmed_eta_minutes` | `INTEGER` | `True` | — |
| `responded_at` | `TIMESTAMP` | `False` | `now()` |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_hospital_responses` (`id`)
- **FKs:**
  - `fk_hospital_responses_allocation_id_allocations`: `['allocation_id']` → `allocations.['id']` (`ondelete=CASCADE`)
  - `fk_hospital_responses_hospital_id_hospitals`: `['hospital_id']` → `hospitals.['id']` (`ondelete=RESTRICT`)
  - `fk_hospital_responses_responded_by_user_id_users`: `['responded_by_user_id']` → `users.['id']` (`ondelete=SET NULL`)
- **Check Constraints:** `ck_hospital_responses_confirmed_eta_non_negative`, `ck_hospital_responses_decision`
- **Indexes:** `ix_hospital_responses_allocation_id` (unique=False), `ix_hospital_responses_decision` (unique=False), `ix_hospital_responses_hospital_decision_responded` (unique=False), `ix_hospital_responses_hospital_id` (unique=False), `ix_hospital_responses_responded_by_user_id` (unique=False)

### `hospital_staff` (374 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `employee_code` | `VARCHAR(50)` | `False` | — |
| `hospital_id` | `UUID` | `False` | — |
| `user_id` | `UUID` | `True` | — |
| `full_name` | `VARCHAR(150)` | `False` | — |
| `staff_role` | `VARCHAR(30)` | `False` | — |
| `department_specialty` | `VARCHAR(100)` | `False` | — |
| `shift` | `VARCHAR(20)` | `False` | — |
| `shift_start_at` | `TIMESTAMP` | `True` | — |
| `shift_end_at` | `TIMESTAMP` | `True` | — |
| `availability_status` | `VARCHAR(20)` | `False` | — |
| `license_number` | `VARCHAR(80)` | `True` | — |
| `is_on_duty` | `BOOLEAN` | `False` | `false` |
| `last_checked_at` | `TIMESTAMP` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_hospital_staff` (`id`)
- **FKs:**
  - `fk_hospital_staff_hospital_id_hospitals`: `['hospital_id']` → `hospitals.['id']` (`ondelete=CASCADE`)
  - `fk_hospital_staff_user_id_users`: `['user_id']` → `users.['id']` (`ondelete=SET NULL`)
- **Unique Constraints:** `uq_hospital_staff_employee_code` (employee_code), `uq_hospital_staff_license_number` (license_number), `uq_hospital_staff_user_id` (user_id)
- **Check Constraints:** `ck_hospital_staff_availability_status`, `ck_hospital_staff_duty_consistency`, `ck_hospital_staff_shift`, `ck_hospital_staff_shift_window`, `ck_hospital_staff_staff_role`
- **Indexes:** `ix_hospital_staff_availability_status` (unique=False), `ix_hospital_staff_dept_avail` (unique=False), `ix_hospital_staff_hospital_role_avail` (unique=False), `ix_hospital_staff_shift_window` (unique=False), `ix_hospital_staff_staff_role` (unique=False), `uq_hospital_staff_employee_code` (unique=True), `uq_hospital_staff_license_number` (unique=True), `uq_hospital_staff_user_id` (unique=True)

### `hospitals` (50 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `name` | `VARCHAR(200)` | `False` | — |
| `code` | `VARCHAR(50)` | `False` | — |
| `address` | `TEXT` | `False` | — |
| `city` | `VARCHAR(100)` | `False` | — |
| `state` | `VARCHAR(100)` | `False` | — |
| `postal_code` | `VARCHAR(20)` | `True` | — |
| `latitude` | `NUMERIC(9, 6)` | `False` | — |
| `longitude` | `NUMERIC(9, 6)` | `False` | — |
| `phone` | `VARCHAR(30)` | `True` | — |
| `emergency_hotline` | `VARCHAR(30)` | `True` | — |
| `email` | `VARCHAR(255)` | `True` | — |
| `hospital_type` | `VARCHAR(50)` | `True` | — |
| `trauma_level` | `INTEGER` | `True` | — |
| `operational_status` | `VARCHAR(11)` | `False` | `'active'::character varying` |
| `is_accepting_emergencies` | `BOOLEAN` | `False` | `true` |
| `specialties` | `JSONB` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_hospitals` (`id`)
- **Unique Constraints:** `uq_hospitals_code` (code)
- **Check Constraints:** `ck_hospitals_latitude_range`, `ck_hospitals_longitude_range`, `ck_hospitals_operational_status`, `ck_hospitals_trauma_level_range`
- **Indexes:** `ix_hospitals_city` (unique=False), `ix_hospitals_is_accepting_emergencies` (unique=False), `ix_hospitals_name` (unique=False), `ix_hospitals_operational_status` (unique=False), `ix_hospitals_status_accepting_city` (unique=False), `uq_hospitals_code` (unique=True)

### `patients` (500 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `external_reference` | `VARCHAR(100)` | `True` | — |
| `full_name` | `VARCHAR(150)` | `True` | — |
| `age` | `INTEGER` | `True` | — |
| `sex` | `VARCHAR(7)` | `False` | `'unknown'::character varying` |
| `blood_type` | `VARCHAR(10)` | `True` | — |
| `phone` | `VARCHAR(30)` | `True` | — |
| `emergency_contact_name` | `VARCHAR(150)` | `True` | — |
| `emergency_contact_phone` | `VARCHAR(30)` | `True` | — |
| `allergies` | `TEXT` | `True` | — |
| `medical_conditions` | `TEXT` | `True` | — |
| `current_medications` | `TEXT` | `True` | — |
| `notes` | `TEXT` | `True` | — |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_patients` (`id`)
- **Unique Constraints:** `uq_patients_external_reference` (external_reference)
- **Check Constraints:** `ck_patients_age_range`, `ck_patients_sex`
- **Indexes:** `uq_patients_external_reference` (unique=True)

### `users` (280 rows)

| Column | PostgreSQL Type | Nullable | Default |
|---|---|---|---|
| `auth_user_id` | `UUID` | `False` | — |
| `email` | `VARCHAR(255)` | `False` | — |
| `full_name` | `VARCHAR(150)` | `False` | — |
| `phone` | `VARCHAR(30)` | `True` | — |
| `role` | `VARCHAR(14)` | `False` | — |
| `hospital_id` | `UUID` | `True` | — |
| `is_active` | `BOOLEAN` | `False` | `true` |
| `id` | `UUID` | `False` | `gen_random_uuid()` |
| `created_at` | `TIMESTAMP` | `False` | `now()` |
| `updated_at` | `TIMESTAMP` | `False` | `now()` |
- **PK:** `pk_users` (`id`)
- **FKs:**
  - `fk_users_hospital_id_hospitals`: `['hospital_id']` → `hospitals.['id']` (`ondelete=SET NULL`)
- **Check Constraints:** `ck_users_role`
- **Indexes:** `ix_users_auth_user_id` (unique=True), `ix_users_email` (unique=True), `ix_users_hospital_id` (unique=False), `ix_users_role` (unique=False)

---

## 6. AI Persistence Table & Checkpoint Readiness

| Table | Purpose | FK Target(s) | Conflict? | Ready for Phase 3? |
|---|---|---|---|---|
| `ai_executions` | Multi-agent execution records, agent I/O, timelines, human approval decisions | `emergencies.id` (nullable, `ON DELETE SET NULL`) | None (does not exist) | YES |
| `ai_hospital_forecasts` | Advisory ML predictions with `model_version` & `feature_hash` (never capacity) | `hospitals.id` (nullable, `ON DELETE SET NULL`) | None (does not exist) | YES |
| `replanning_events` | Dynamic replanning history linking previous/new executions & excluded hospitals | `emergencies.id` (nullable, `ON DELETE SET NULL`) | None (does not exist) | YES |
| `lg_checkpoints` *(optional separate setup)* | Durable LangGraph state checkpoints via pure-Python `Pg8000CheckpointSaver` | None | None (does not exist) | YES (after explicit `setup()` approval) |
| `lg_checkpoint_writes` *(optional separate setup)* | Durable LangGraph pending interrupt writes | None | None (does not exist) | YES (after explicit `setup()` approval) |

---

## 7. Risks, Data-Safety Assessment & Recommendations

- **Risk to existing 5,435 rows:** **NONE** from `9d4f7c2b1e08_add_ai_engine_persistence_tables.py` — it executes only `CREATE TABLE` and `CREATE INDEX` for three brand-new tables. No `ALTER TABLE`, `DROP`, `UPDATE`, or `DELETE` touches Member 2's 10 tables.
- **FK lock caution:** Adding nullable FKs to `emergencies(id)` and `hospitals(id)` briefly acquires a lightweight `SHARE ROW EXCLUSIVE` lock during `CREATE TABLE`. With 50 hospitals / 500 emergencies this completes in milliseconds; still run during a quiet window.
- **Rollback strategy:** `alembic downgrade 8c2d9a41e7f0` cleanly drops only `replanning_events`, `ai_hospital_forecasts`, and `ai_executions`, returning the database to its exact current state (`8c2d9a41e7f0`).
- **Checkpoint driver note:** Use pure-Python **`Pg8000CheckpointSaver`** (not `psycopg-binary`, which is blocked by Windows Application Control on this host). Keep `PersistentSQLiteSaver` as fallback until live `pg8000` checkpoint tests pass.
- **Non-issue note on `TIMESTAMP` vs `DATETIME`:** SQLAlchemy's `inspect()` returns PostgreSQL `TIMESTAMP` as its generic type label even for `TIMESTAMPTZ` columns (`DateTime(timezone=True)`). No column migration is needed.

---

## 8. Exact Next Steps (Awaiting Explicit Approval)

1. **Approve Alembic migration:** Run `alembic -c alembic.ini upgrade 9d4f7c2b1e08` (creates `ai_executions`, `ai_hospital_forecasts`, `replanning_events` only).
2. **Approve LangGraph checkpoint tables:** Explicitly invoke `Pg8000CheckpointSaver.setup()` once (creates `lg_checkpoints`, `lg_checkpoint_writes` only).
3. **Verify live persistence on Supabase:** Run live `Pg8000CheckpointSaver` interrupt/resume/restart/concurrency tests, `/db-health`, and end-to-end persistence verification using clearly labeled test IDs (cleaned up afterwards or left isolated).
4. **Keep SQLite checkpointer** untouched until all live PostgreSQL verification checks pass.

**Final Readiness Verdict:** **READY FOR PHASE 3** (pending your explicit approval to execute `alembic upgrade 9d4f7c2b1e08` and `Pg8000CheckpointSaver.setup()`).
