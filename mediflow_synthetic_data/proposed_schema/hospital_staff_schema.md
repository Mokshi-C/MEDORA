# Implemented Schema: `hospital_staff`

> **Status:** Model and separate Alembic migration `8c2d9a41e7f0` (`down_revision = '5f7f9376004a'`) are **implemented in code** — **NOT yet executed against Supabase**. Existing initial migration `5f7f9376004a` and `ambulances.assigned_paramedic_id` remain untouched.

## 1. Readiness Semantics (Corrected)

| `availability_status` | `is_on_duty` | Readiness Tier | Default Weight | Shift Requirement |
| --- | :---: | --- | :---: | --- |
| `available` | `true` | **immediate** | `1.00` | `shift_start_at <= reported_at < shift_end_at` |
| `on_duty_busy` | `true` | **reduced** | `0.35` | `shift_start_at <= reported_at < shift_end_at` |
| `on_call` | `false` | **conditional / weighted** | `0.60` | Covered window (or flexible `NULL`/`NULL`) — **do NOT exclude via `is_on_duty = true`** |
| `off_shift` | `false` | **unavailable** | `0.00` | Outside active window |

Implemented in [staff_readiness.py](file:///c:/Users/MOKSHITHA/OneDrive/Desktop/MediFlow/backend/app/services/staff_readiness.py) (standalone helper; existing API routes unchanged).

## 2. Columns, Constraints & Non-Redundant Indexes

- **Table:** `public.hospital_staff` (`backend/app/models/hospital_staff.py`)
- **Primary Key:** `pk_hospital_staff` (`id UUID`)
- **Unique Constraints:** `uq_hospital_staff_employee_code`, `uq_hospital_staff_license_number`, `uq_hospital_staff_user_id`
- **Foreign Keys:**
  - `fk_hospital_staff_hospital_id_hospitals` (`hospital_id` → `hospitals.id`, `ON DELETE CASCADE`)
  - `fk_hospital_staff_user_id_users` (`user_id` → `users.id`, `ON DELETE SET NULL`)
- **CHECK Constraints:**
  - `ck_hospital_staff_staff_role`, `ck_hospital_staff_shift`, `ck_hospital_staff_availability_status`
  - `ck_hospital_staff_duty_consistency`: `(available/on_duty_busy & is_on_duty=true) OR (on_call/off_shift & is_on_duty=false)`
  - `ck_hospital_staff_shift_window`: `(shift_start_at IS NULL AND shift_end_at IS NULL) OR (both NOT NULL AND shift_end_at > shift_start_at)`
- **Indexes (5 non-redundant):**
  - `ix_hospital_staff_hospital_role_avail` on `(hospital_id, staff_role, availability_status)`
  - `ix_hospital_staff_dept_avail` on `(department_specialty, availability_status)`
  - `ix_hospital_staff_shift_window` on `(hospital_id, shift_start_at, shift_end_at)` *(partial: `WHERE shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL`)*
  - `ix_hospital_staff_staff_role` on `(staff_role)`
  - `ix_hospital_staff_availability_status` on `(availability_status)`

## 3. CSV Import Transformation (`hospital_staff.csv` — 374 rows)

Before importing (only after both migrations `5f7f9376004a` and `8c2d9a41e7f0` are applied):
1. Rename `hospital_uuid` → `hospital_id`
2. Drop helper column `hospital_code`
3. Convert empty string `""` in `user_id` (`324` rows) to SQL `NULL`
4. Load after `hospitals.csv` and `users.csv`
