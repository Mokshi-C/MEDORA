# Separate Migration Proposal: `add_hospital_staff_table`

> **Status:** PROPOSAL ONLY — **Do NOT modify `5f7f9376004a_initial_mediflow_schema.py` and do NOT execute until approved.**

## Implementation Steps (After `5f7f9376004a` Is Applied)

1. Add three `str, Enum` definitions in `backend/app/models/enums.py`:
   - `StaffRole` (`doctor`, `nurse`, `emergency_physician`, `surgeon`, `anaesthesiologist`, `icu_specialist`, `paramedic`)
   - `ShiftType` (`morning`, `afternoon`, `night`)
   - `StaffAvailabilityStatus` (`available`, `on_duty_busy`, `on_call`, `off_shift`)
2. Create `backend/app/models/hospital_staff.py` using `UUIDPrimaryKeyMixin`, `TimestampMixin`, `Base`, and `native_enum=False, create_constraint=True` (matching existing repo conventions).
3. Export `HospitalStaff` from `backend/app/models/__init__.py`.
4. Add `staff_members: Mapped[list[HospitalStaff]] = relationship(back_populates="hospital", cascade="all, delete-orphan")` on `Hospital`.
5. Generate a **separate** Alembic revision chained on `down_revision = '5f7f9376004a'`:
   ```powershell
   Set-Location backend
   .\venv\Scripts\python.exe -m alembic -c ../alembic.ini revision --autogenerate -m "add_hospital_staff_table"
   ```

## Draft DDL Reference (For Review Only)

```sql
CREATE TABLE hospital_staff (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    employee_code VARCHAR(50) NOT NULL,
    hospital_id UUID NOT NULL,
    user_id UUID,
    full_name VARCHAR(150) NOT NULL,
    staff_role VARCHAR(30) NOT NULL,
    department_specialty VARCHAR(100) NOT NULL,
    shift VARCHAR(20) NOT NULL,
    availability_status VARCHAR(20) NOT NULL,
    license_number VARCHAR(80),
    is_on_duty BOOLEAN DEFAULT false NOT NULL,
    last_checked_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_hospital_staff PRIMARY KEY (id),
    CONSTRAINT uq_hospital_staff_employee_code UNIQUE (employee_code),
    CONSTRAINT uq_hospital_staff_license_number UNIQUE (license_number),
    CONSTRAINT fk_hospital_staff_hospital_id_hospitals
        FOREIGN KEY (hospital_id) REFERENCES hospitals (id) ON DELETE CASCADE,
    CONSTRAINT fk_hospital_staff_user_id_users
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_hospital_staff_staff_role CHECK (staff_role IN (
        'doctor', 'nurse', 'emergency_physician', 'surgeon',
        'anaesthesiologist', 'icu_specialist', 'paramedic'
    )),
    CONSTRAINT ck_hospital_staff_shift CHECK (shift IN ('morning', 'afternoon', 'night')),
    CONSTRAINT ck_hospital_staff_availability_status CHECK (availability_status IN (
        'available', 'on_duty_busy', 'on_call', 'off_shift'
    )),
    CONSTRAINT ck_hospital_staff_duty_consistency CHECK (
        (availability_status IN ('available', 'on_duty_busy') AND is_on_duty = true)
        OR (availability_status IN ('on_call', 'off_shift') AND is_on_duty = false)
    )
);

CREATE INDEX ix_hospital_staff_hospital_id ON hospital_staff (hospital_id);
CREATE INDEX ix_hospital_staff_user_id ON hospital_staff (user_id);
CREATE INDEX ix_hospital_staff_hospital_role_avail
    ON hospital_staff (hospital_id, staff_role, availability_status);
CREATE INDEX ix_hospital_staff_dept_avail
    ON hospital_staff (department_specialty, availability_status);
```

## Optional Post-MVP Table
- **`hospital_forecasts`**: Store Member 1's ML forecast outputs separately from `hospital_resources` (never overwrite operational inventory with predicted values).
