# MediFlow AI – Synthetic Dataset Validation Report

- **Dataset label:** Synthetic June 2025 operational scenario (`2025-06-30T06:00:00+00:00`) — **NOT live hospital data**
- **Overall result:** ALL CHECKS PASSED
- **Checks run:** 78 (`78` PASS, `0` FAIL)
- **Random seed:** `42` (deterministic / reproducible)
- **Database modified:** No (CSV generation & offline validation only)

## Check Results

| Check | Status | Details |
| --- | :---: | --- |
| `schema_parity:hospitals` | **PASS** | cols=19, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:hospitals` | **PASS** | rows=50, dup_ids=0, bad_uuids=0 |
| `schema_parity:hospital_resources` | **PASS** | cols=11, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:hospital_resources` | **PASS** | rows=550, dup_ids=0, bad_uuids=0 |
| `schema_parity:users` | **PASS** | cols=10, missing=[], extra=[], type_errors=0, null_errors=0 |
| `security:no_password_column` | **PASS** | Verified no password fields in users.csv |
| `pk_uuid:users` | **PASS** | rows=280, dup_ids=0, bad_uuids=0 |
| `schema_parity:patients` | **PASS** | cols=15, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:patients` | **PASS** | rows=500, dup_ids=0, bad_uuids=0 |
| `schema_parity:ambulances` | **PASS** | cols=15, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:ambulances` | **PASS** | rows=150, dup_ids=0, bad_uuids=0 |
| `schema_parity:emergencies` | **PASS** | cols=20, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:emergencies` | **PASS** | rows=500, dup_ids=0, bad_uuids=0 |
| `schema_parity:allocations` | **PASS** | cols=20, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:allocations` | **PASS** | rows=300, dup_ids=0, bad_uuids=0 |
| `schema_parity:hospital_responses` | **PASS** | cols=11, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:hospital_responses` | **PASS** | rows=214, dup_ids=0, bad_uuids=0 |
| `schema_parity:audit_logs` | **PASS** | cols=14, missing=[], extra=[], type_errors=0, null_errors=0 |
| `pk_uuid:audit_logs` | **PASS** | rows=2517, dup_ids=0, bad_uuids=0 |
| `unique:hospitals(code)` | **PASS** | checked=50, duplicates=0 |
| `unique:users(auth_user_id)` | **PASS** | checked=280, duplicates=0 |
| `unique:users(email)` | **PASS** | checked=280, duplicates=0 |
| `unique:patients(external_reference)` | **PASS** | checked=450, duplicates=0 |
| `unique:ambulances(vehicle_number)` | **PASS** | checked=150, duplicates=0 |
| `unique:ambulances(call_sign)` | **PASS** | checked=150, duplicates=0 |
| `unique:emergencies(case_number)` | **PASS** | checked=500, duplicates=0 |
| `unique:hospital_resources(hospital_id,resource_type)` | **PASS** | checked=550, duplicates=0 |
| `enum:hospitals.operational_status` | **PASS** | invalid=[] |
| `enum:hospital_resources.resource_type` | **PASS** | invalid=[] |
| `enum:users.role` | **PASS** | invalid=[] |
| `enum:patients.sex` | **PASS** | invalid=[] |
| `enum:ambulances.ambulance_type` | **PASS** | invalid=[] |
| `enum:ambulances.status` | **PASS** | invalid=[] |
| `enum:emergencies.severity` | **PASS** | invalid=[] |
| `enum:emergencies.status` | **PASS** | invalid=[] |
| `enum:allocations.status` | **PASS** | invalid=[] |
| `enum:hospital_responses.decision` | **PASS** | invalid=[] |
| `enum:audit_logs.actor_type` | **PASS** | invalid=[] |
| `fk:hospital_resources.hospital_id->hospitals` | **PASS** | checked=550, orphans=0 |
| `fk:users.hospital_id->hospitals` | **PASS** | checked=260, orphans=0 |
| `fk:ambulances.home_hospital_id->hospitals` | **PASS** | checked=150, orphans=0 |
| `fk:ambulances.assigned_paramedic_id->users` | **PASS** | checked=130, orphans=0 |
| `fk:emergencies.patient_id->patients` | **PASS** | checked=500, orphans=0 |
| `fk:emergencies.reported_by_user_id->users` | **PASS** | checked=500, orphans=0 |
| `fk:allocations.emergency_id->emergencies` | **PASS** | checked=300, orphans=0 |
| `fk:allocations.hospital_id->hospitals` | **PASS** | checked=300, orphans=0 |
| `fk:allocations.resource_id->hospital_resources` | **PASS** | checked=300, orphans=0 |
| `fk:allocations.ambulance_id->ambulances` | **PASS** | checked=300, orphans=0 |
| `fk:allocations.created_by_user_id->users` | **PASS** | checked=300, orphans=0 |
| `fk:hospital_responses.allocation_id->allocations` | **PASS** | checked=214, orphans=0 |
| `fk:hospital_responses.hospital_id->hospitals` | **PASS** | checked=214, orphans=0 |
| `fk:hospital_responses.responded_by_user_id->users` | **PASS** | checked=214, orphans=0 |
| `fk:audit_logs.actor_user_id->users` | **PASS** | checked=1675, orphans=0 |
| `fk:audit_logs.emergency_id->emergencies` | **PASS** | checked=1917, orphans=0 |
| `semantic_fk:allocation_resource_belongs_to_hospital` | **PASS** | Verified every allocated resource belongs to its allocation hospital |
| `semantic_fk:response_hospital_matches_allocation` | **PASS** | Verified every hospital_response hospital matches its allocation |
| `constraints:hospital_resources_balance_and_reservations` | **PASS** | checked=550, failures=0 |
| `constraint:single_active_allocation_per_emergency` | **PASS** | active_emergencies=139 |
| `constraint:active_allocations_only_on_accepting_hospitals` | **PASS** | Verified accepting=true |
| `constraint:allocation_quantity_positive` | **PASS** | Verified all quantity_allocated > 0 |
| `temporal:no_operational_timestamps_after_scenario` | **PASS** | anchor=2025-06-30T06:00:00+00:00, violations=0 |
| `temporal:allocation_ttl_consistency` | **PASS** | ttl_violations=0 |
| `temporal:logical_event_ordering` | **PASS** | ordering_errors=0 |
| `audit:chronologically_ordered` | **PASS** | entries=2517 |
| `audit:all_hospitals_registered` | **PASS** | expected=50 |
| `audit:all_resources_updated` | **PASS** | expected=550 |
| `audit:all_emergencies_created` | **PASS** | expected=500 |
| `audit:all_progressed_emergencies_have_status_event` | **PASS** | progressed=434, missing=0 |
| `audit:all_allocations_created` | **PASS** | expected=300 |
| `audit:all_hospital_responses_audited` | **PASS** | responses=214, missing=0 |
| `audit:all_released_allocations_have_release_event` | **PASS** | released_events=85, rejected_expired_cancelled=85 |
| `audit:append_only_no_updated_at` | **PASS** | Verified append-only columns |
| `staff:integrity_uniqueness_and_duty_consistency` | **PASS** | rows=374, emp_dups=0, lic_dups=0, user_dups=0, bad_h=0, bad_u=0, bad_duty=0, future_ts=0 |
| `staff:shift_windows_and_readiness_coverage` | **PASS** | rows=374, bad_shift_pairs=0, bad_coverage=0 |
| `integration:hospital_id_mapping_H001_H050` | **PASS** | mapped=50 |
| `integration:general_beds_forecast_mapping.csv` | **PASS** | rows=35850, origin=2025-05-31 00:00:00+00:00..2025-06-29 20:00:00+00:00, bad_uuids=0 |
| `integration:icu_beds_forecast_mapping.csv` | **PASS** | rows=35850, origin=2025-05-31 00:00:00+00:00..2025-06-29 20:00:00+00:00, bad_uuids=0 |
| `integration:emergency_demand_forecast_mapping.csv` | **PASS** | rows=35850, origin=2025-05-31 00:00:00+00:00..2025-06-29 20:00:00+00:00, bad_uuids=0 |
