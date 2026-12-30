# MEDORA — Final System Verification Report

- **Audit Timestamp (UTC):** `2026-12-29T18:37:05.730056+00:00`
- **Mode:** 100% READ-ONLY against Supabase PostgreSQL (`SET TRANSACTION READ ONLY` — zero records created, modified, or deleted)
- **Live Backend:** `http://127.0.0.1:8000` (Python `3.13.9`, `Pg8000CheckpointSaver`, OR-Tools CP-SAT, LangGraph, 4 ML model entries)
- **Live Frontend:** `http://localhost:5173` (production build verified: `tsc -b && vite build`, `9.10s`, `0` errors)

---

## 1. Verification Matrix (Honest Status)

| Verification Area | Status | Evidence |
|---|---|---|
| Interactive Chrome Browser Click-Through & Screenshots | **BLOCKED** | Chrome remote debugging unavailable (`DevToolsActivePort` missing at `C:\Users\merwi\AppData\Local\Google\Chrome\User Data\DevToolsActivePort`). No browser pages opened or invented. |
| Live REST API Endpoints (`16` read/inference probes) | **PASS (`16/16` HTTP `200`)** | All endpoints responded `HTTP 200` with zero credential leaks. |
| Live Supabase `ai_executions` Records | **PASS** | `3` real records verified (including `EXEC-858EAFAC92` approved `OPTIMAL` `H023`). |
| Live Supabase `replanning_events` Records | **PASS** | `1` real record verified (`EXEC-D44BBA00D1` `H009` → `EXEC-034324AFB7` `H046`, `OPTIMAL`). |
| Live Supabase `ai_hospital_forecasts` Records | **PASS (WITH KNOWN DUPLICATES)** | `250` rows: `50` unique hospitals × `4` models (`200`) + `50` duplicate `general_beds` rows from the earlier pre-fix timed-out batch. |
| Original 11 Member 2 Tables (`5,436` rows) | **PASS** | All `11` tables match exact pre-migration counts. |
| Frontend Secret Scan (`frontend/src` & `frontend/dist`) | **PASS** | `0` credential/DSN/secret hits found. |
| HTTP Security Headers | **PASS** | `x-content-type-options: nosniff`, `x-frame-options: DENY`, `referrer-policy: strict-origin-when-cross-origin`, `cache-control: no-store`. |
| Production Auth / RBAC on AI & Approval Endpoints | **BLOCKER (NOT ENABLED)** | Unauthenticated `POST /api/v1/ai/approvals/NONEXISTENT/approve` returned `HTTP 404` instead of `401`. |
| Previous Live End-to-End Flow (`verify_phase9_live_supabase.py`) | **PASS (prior turn)** | Covered normal emergency approve, reject → dynamic replanning → approve alternative, duplicate `HTTP 409`, and `200`-row bulk forecast refresh. |

---

## 2. API Latency Measurements

| Method | Endpoint | HTTP | Latency (ms) | Bytes | Secret Leak? |
|---|---|---:|---:|---:|---|
| `GET` | `/health` | 200 | **3.0** | 794 | `False` |
| `GET` | `/ai/db-health` | 200 | **2273.4** | 209 | `False` |
| `GET` | `/ai/models/status` | 200 | **6.2** | 1,665 | `False` |
| `GET` | `/ai/persistence/status` | 200 | **3423.9** | 527 | `False` |
| `GET` | `/dashboard/summary` | 200 | **21.9** | 520 | `False` |
| `GET` | `/hospitals?limit=50` | 200 | **29.8** | 153,991 | `False` |
| `GET` | `/emergencies?limit=20` | 200 | **31.4** | 39,037 | `False` |
| `GET` | `/ai/executions?limit=20` | 200 | **23.1** | 9,439 | `False` |
| `GET` | `/ai/persistence/executions?limit=20` | 200 | **1522.8** | 2,233 | `False` |
| `GET` | `/ai/persistence/forecasts?limit=20` | 200 | **1720.5** | 10,060 | `False` |
| `GET` | `/ai/persistence/replanning-events?limit=20` | 200 | **1848.7** | 1,641 | `False` |
| `GET` | `/ai/approvals/pending` | 200 | **25.4** | 4,711 | `False` |
| `POST` | `/ai/predictions/general-beds` | 200 | **295.7** | 1,119 | `False` |
| `POST` | `/ai/predictions/icu-beds` | 200 | **254.0** | 1,101 | `False` |
| `POST` | `/ai/predictions/emergency-demand` | 200 | **238.0** | 1,122 | `False` |
| `POST` | `/ai/predictions/emergency-demand` | 200 | **102.0** | 1,119 | `False` |

### Performance Findings & Bottlenecks
- **Remote Supabase baseline RTT (`SELECT 1`):** **`168.64 ms`** (Windows host → `aws-0-eu-west-1.pooler.supabase.com:5432`).
- **Local endpoints & ML inference are fast:** `/health` (`3.0 ms`), `/ai/models/status` (`6.2 ms`), `/dashboard/summary` (`21.9 ms`), `/hospitals` (`29.8 ms`), `emergency-demand v2` (`102.0 ms`), `v1` (`238.0 ms`), `icu-beds` (`254.0 ms`), `general-beds` (`295.7 ms`).
- **Slow PostgreSQL endpoints (unnecessary sequential round-trips):**
  - `GET /ai/persistence/status` (`3,423.9 ms`): executes `count_checkpoints()` + `SELECT 1` + 4 sequential `COUNT(*)` queries (6 sequential WAN round-trips).
  - `GET /ai/db-health` (`2,273.4 ms`): executes `SELECT 1` + 4 sequential `COUNT(*)` queries (5 sequential WAN round-trips).
  - **Recommended fix:** Combine table counts into a single SQL query using scalar subqueries `(SELECT COUNT(*) FROM ...)` (reduces 5–6 round-trips to **1**).
  - **Hosting recommendation:** Co-locate the FastAPI backend in `eu-west-1` to drop DB RTT from `~169 ms` to `< 5 ms`.

---

## 3. Read-Only Supabase PostgreSQL Audit

### Table Row Counts (All 16 Public Tables)

| Table | Rows | Category |
|---|---:|---|
| `ai_executions` | 3 | AI / Checkpoint (New) |
| `ai_hospital_forecasts` | 250 | AI / Checkpoint (New) |
| `alembic_version` | 1 | Original (Preserved) |
| `allocations` | 300 | Original (Preserved) |
| `ambulances` | 150 | Original (Preserved) |
| `audit_logs` | 2,517 | Original (Preserved) |
| `emergencies` | 500 | Original (Preserved) |
| `hospital_resources` | 550 | Original (Preserved) |
| `hospital_responses` | 214 | Original (Preserved) |
| `hospital_staff` | 374 | Original (Preserved) |
| `hospitals` | 50 | Original (Preserved) |
| `lg_checkpoint_writes` | 291 | AI / Checkpoint (New) |
| `lg_checkpoints` | 30 | AI / Checkpoint (New) |
| `patients` | 500 | Original (Preserved) |
| `replanning_events` | 1 | AI / Checkpoint (New) |
| `users` | 280 | Original (Preserved) |

### `ai_executions` Records

| Execution ID | Emergency | Status | Approval | Assigned | Solver | Demand Model |
|---|---|---|---|---|---|---|
| `EXEC-034324AFB7` | `EMG-P9-S2-68396` | `approved_for_manual_dispatch` | `approved` | `H046` | `OPTIMAL` | `v2_poisson_trend_candidate` |
| `EXEC-D44BBA00D1` | `EMG-P9-S2-68396` | `rejected_by_human_reviewer` | `rejected` | `H009` | `OPTIMAL` | `v2_poisson_trend_candidate` |
| `EXEC-858EAFAC92` | `EMG-P9-S1-68396` | `approved_for_manual_dispatch` | `approved` | `H023` | `OPTIMAL` | `synthetic_xgboost_v1` |

### `replanning_events` Records

| Event ID | Prev Exec | New Exec | Emergency | Transition | Solver | Reviewer |
|---|---|---|---|---|---|---|
| `EVT-RP-BA00D1-9A4892` | `EXEC-D44BBA00D1` | `EXEC-034324AFB7` | `EMG-P9-S2-68396` | `H009` → `H046` | `OPTIMAL` | `DR-SUP-P9` |

### `ai_hospital_forecasts` Breakdown & Duplicate Audit

| Model Name | Model Version | Total Rows | Distinct Hospitals | Distinct Hashes |
|---|---|---:|---:|---:|
| `emergency_demand` | `synthetic_xgboost_v1` | 50 | 50 | 50 |
| `emergency_demand` | `v2_poisson_trend_candidate` | 50 | 50 | 50 |
| `general_beds` | `synthetic_xgboost_v1` | 100 | 50 | 50 |
| `icu_beds` | `synthetic_xgboost_v1` | 50 | 50 | 50 |

- **Duplicate forecast groups detected:** `50` (`50` extra rows)
- **Root cause confirmed:** ALL `50` duplicate rows belong exclusively to **`general_beds` (`synthetic_xgboost_v1`)** — the exact partial batch committed by the pre-fix per-row loop before the 120s timeout aborted. `icu_beds`, `emergency_demand` V1, and `emergency_demand` V2 each have exactly `50` rows with `50/50` unique feature hashes.
- **Audit rule honored:** Zero duplicate rows were deleted or modified during this read-only audit. **Optional cleanup (requires approval):** deduplicate the older `50` `general_beds` rows AND add a unique index/upsert constraint on `(hospital_code, model_name, model_version, as_of_timestamp_utc, feature_hash)` if idempotent forecast snapshots are desired.

### `lg_checkpoints` Active Threads

- `WF-EMG-P9-S1-68396-463f6e`: `10` checkpoints
- `WF-EMG-P9-S2-68396-2ddd10`: `10` checkpoints
- `WF-RP-EMG-P9-S2-68396-a928da`: `10` checkpoints

---

## 4. Security Audit

- **Frontend secret/credential scan (`frontend/src`, `frontend/dist`):** **`0` hits** (clean).
- **API response credential leak check (`16` probed responses):** **`0` leaks**.
- **HTTP security headers:**
  - `x-content-type-options: nosniff`
  - `x-frame-options: DENY`
  - `referrer-policy: strict-origin-when-cross-origin`
  - `cache-control: no-store`
- **Auth / RBAC probe (`POST /api/v1/ai/approvals/NONEXISTENT/approve`):** **`HTTP 404 (optional API key is NOT enabled in current local env)`**
  - **Security Gap:** Currently in local development mode, `API_KEY` / Supabase JWT verification is disabled, allowing unauthenticated requests to read `/ai/persistence/*` and invoke approval endpoints. **Must enable authentication + role-based access control (RBAC)** before deploying beyond localhost.

---

## 5. Remaining Production Blockers & Honest Limitations

1. **Authentication & RBAC (HIGH — Production Blocker):** Enable verified Supabase JWT / API-key auth and role checks on all `/api/v1/ai/approvals/*`, `/api/v1/ai/executions/*`, `/api/v1/ai/persistence/*`, and hospital mutation endpoints.
2. **Forecast Deduplication (MEDIUM):** Remove the `50` duplicate `general_beds` rows from the pre-fix timed-out run (with approval) and add a unique constraint/upsert key for idempotent forecast refreshes.
3. **WAN Latency / Sequential DB Health Queries (MEDIUM):** Combine the 5–6 sequential `COUNT(*)` round-trips in `/ai/db-health` and `/ai/persistence/status` into a single SQL statement, and deploy FastAPI in `eu-west-1` near Supabase.
4. **Interactive Browser Audit (LOW — Environment):** Re-run Chrome UI click-through once Chrome remote debugging (`chrome://inspect/#remote-debugging`) is enabled to capture visual screenshots and verify zero browser console errors.
5. **Synthetic Data Disclaimer (IMPORTANT):** All ML models (`general_beds`, `icu_beds`, `emergency_demand` V1 default, `emergency_demand_v2` challenger) are trained and evaluated on synthetic datasets only and do not establish real-world clinical accuracy.
