# MediFlow AI – Backend API Contract (v1)

Base URL: `/api/v1`  
Interactive OpenAPI docs: `/docs` · Schema JSON: `/openapi.json`

This contract defines the stable REST interface between the backend (Member 2), frontend, and the AI coordination engine (Member 1). All IDs are PostgreSQL UUIDs and all timestamps are ISO-8601 UTC (`DateTime(timezone=True)`).

---

## 1. Conventions

### Pagination envelope
List endpoints return:
```json
{
  "items": [],
  "total": 0,
  "limit": 50,
  "offset": 0
}
```

### Safe error envelope
All domain and database errors return:
```json
{
  "detail": "Human-readable safe message",
  "code": "machine_readable_code"
}
```

| HTTP | Code | Meaning |
| --- | --- | --- |
| 404 | `not_found` | Entity ID does not exist |
| 409 | `conflict` / `integrity_conflict` | Duplicate key or constraint violation |
| 409 | `version_mismatch` / `concurrent_modification` | Optimistic lock conflict — re-fetch and retry |
| 409 | `insufficient_resource` | Requested quantity exceeds `available_quantity` |
| 409 | `active_allocation_exists` | Emergency already has an active allocation |
| 409 | `hospital_unavailable` | Hospital is offline, diverting, or not accepting emergencies |
| 409 | `ambulance_unavailable` | Ambulance status is not `available` |
| 422 | `invalid_state` / FastAPI validation | Invalid payload or illegal state transition |
| 503 | `database_unavailable` | Database temporarily unreachable |

### Optional AI/user audit attribution
Write endpoints accept an optional `audit` object (stored in `audit_logs`):
```json
{
  "audit": {
    "actor_user_id": null,
    "actor_type": "ai_agent",
    "actor_label": "allocation_agent",
    "request_id": "req-12345"
  }
}
```
`actor_type`: `user` | `ai_agent` | `system` | `hospital_webhook`.

---

## 2. Health Endpoints (root)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Service welcome / liveness |
| `GET` | `/health` | Backend health probe |
| `GET` | `/db-health` | Supabase PostgreSQL connectivity check |

---

## 3. Hospitals (`/api/v1/hospitals`)

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/hospitals` | Register a hospital (`201`) |
| `GET` | `/hospitals` | List hospitals (filters: `city`, `operational_status`, `is_accepting_emergencies`, `limit`, `offset`) |
| `GET` | `/hospitals/{hospital_id}` | Get hospital by UUID |
| `PATCH` | `/hospitals/{hospital_id}` | Update hospital profile fields |
| `PATCH` | `/hospitals/{hospital_id}/status` | Update `operational_status` (auto-sets `is_accepting_emergencies=false` for `offline`/`maintenance`/`diverting` unless explicitly overridden) |

`operational_status`: `active` | `overloaded` | `diverting` | `maintenance` | `offline`.

---

## 4. Hospital Resources (`/api/v1/resources`)

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/resources/hospitals/{hospital_id}` | List all resource inventory rows for a hospital |
| `PUT` | `/resources/hospitals/{hospital_id}/{resource_type}` | Create or update `total_quantity`, `available_quantity`, `reserved_quantity` (supports optional `expected_version`) |
| `POST` | `/resources/hospitals/{hospital_id}/{resource_type}/reserve` | Atomically reserve `quantity` (`SELECT ... FOR UPDATE` + optional `expected_version`) |
| `POST` | `/resources/hospitals/{hospital_id}/{resource_type}/release` | Atomically release reserved `quantity` back to `available_quantity` |

`resource_type`: `icu_bed` | `general_bed` | `emergency_bed` | `ventilator` | `oxygen_unit` | `operating_theater` | `blood_unit` | `cardiac_monitor` | `defibrillator` | `ct_scanner` | `mri_scanner`.

**Invariants enforced at API and DB levels:**
- `total_quantity >= 0`, `available_quantity >= 0`, `reserved_quantity >= 0`
- `available_quantity + reserved_quantity <= total_quantity`
- `version >= 1` (incremented on every update for optimistic locking)

---

## 5. Patients (`/api/v1/patients`)

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/patients` | Register patient (`201`; identity fields nullable for unidentified emergencies) |
| `GET` | `/patients/{patient_id}` | Retrieve patient record |
| `PATCH` | `/patients/{patient_id}` | Update patient record |

---

## 6. Emergencies (`/api/v1/emergencies`)

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/emergencies` | Create emergency case (`201`) |
| `GET` | `/emergencies` | List emergencies (filters: `severity`, `status`, `limit`, `offset`) |
| `GET` | `/emergencies/{emergency_id}` | Retrieve emergency by UUID |
| `PATCH` | `/emergencies/{emergency_id}/status` | Update status (auto-populates `resolved_at` when transitioning to `resolved`) |

- `severity`: `critical` | `high` | `medium` | `low`
- `status`: `reported` | `triaged` | `allocating` | `allocated` | `in_transit` | `arrived` | `resolved` | `cancelled`

---

## 7. Ambulances (`/api/v1/ambulances`)

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/ambulances` | Register ambulance (`201`) |
| `GET` | `/ambulances` | List ambulances (filters: `status`, `limit`, `offset`) |
| `GET` | `/ambulances/{ambulance_id}` | Retrieve ambulance by UUID |
| `PATCH` | `/ambulances/{ambulance_id}/status` | Update operational status |
| `PATCH` | `/ambulances/{ambulance_id}/location` | Update `current_latitude`, `current_longitude` (auto-updates `last_location_at`) |

- `ambulance_type`: `basic` | `advanced` | `icu` | `neonatal` | `air`
- `status`: `available` | `dispatched` | `en_route_to_patient` | `at_scene` | `transporting` | `at_hospital` | `maintenance` | `offline`

---

## 8. Allocations & Hospital Responses (`/api/v1/allocations`)

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/allocations` | Create allocation (`201`); when `resource_id` is supplied and `reserve_resource=true`, atomically locks & reserves inventory inside the same DB transaction and records `revalidation_version` |
| `GET` | `/allocations` | List allocations (filters: `emergency_id`, `hospital_id`, `status`, `limit`, `offset`) |
| `GET` | `/allocations/{allocation_id}` | Get allocation by UUID |
| `POST` | `/allocations/{allocation_id}/decision` | Record hospital `accepted` / `conditional` / `rejected` decision; on `rejected`, atomically releases reserved resources and sets emergency back to `allocating` |
| `GET` | `/allocations/{allocation_id}/audit-logs` | Read audit log entries for an allocation (omits `ip_address`) |

- Allocation `status`: `pending` | `reserved` | `confirmed` | `en_route` | `arrived` | `rejected` | `cancelled` | `expired` | `completed`
- Decision `decision`: `accepted` | `rejected` | `conditional`

---

## 9. Dashboard (`/api/v1/dashboard`)

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/dashboard/summary` | Aggregate counts across hospitals, emergencies (by status & severity), ambulances (by status), allocations (by status), and resources (available & reserved by type) |

---

## 10. Integration Workflow for Member 1's AI Engine

1. Read incoming cases: `GET /api/v1/emergencies?status=reported` (or `triaged` / `allocating`).
2. Read candidate hospitals: `GET /api/v1/hospitals?is_accepting_emergencies=true&operational_status=active`.
3. Read live inventory & `version` token: `GET /api/v1/resources/hospitals/{hospital_id}`.
4. Read available ambulances: `GET /api/v1/ambulances?status=available`.
5. Submit ranked recommendation: `POST /api/v1/allocations` with:
   - `resource_id`, `quantity_allocated`, `reserve_resource: true`
   - `expected_resource_version` set to the `version` returned in step 3
   - `priority_score`, `distance_km`, `estimated_eta_minutes`, `rationale`
   - `audit: { "actor_type": "ai_agent", "actor_label": "allocation_agent" }`
6. Handle `409 version_mismatch` or `409 insufficient_resource` by refreshing inventory (step 3) and selecting the next candidate hospital.
7. If a hospital submits `decision: "rejected"` via `POST /api/v1/allocations/{allocation_id}/decision`, the backend atomically releases reserved inventory and returns the emergency to `status: "allocating"`, ready for automatic re-allocation.
