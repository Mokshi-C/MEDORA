# MEDORA – Phase 10 Security & RBAC Report

**Date:** 2026-12-30 (IST) / 2026-12-29 (UTC)
**Project:** `C:\Users\merwi\OneDrive\Desktop\mediflow`
**Scope:** Supabase Auth JWT Verification, Backend-Enforced RBAC, Protected Endpoints & WebSocket, Frontend Auth Integration, Negative Security Testing

---

## 1. Executive Summary

Phase 10 implemented **Supabase JWT authentication**, **backend-enforced Role-Based Access Control (RBAC)** across FastAPI REST endpoints and the `/ws/live` WebSocket stream, **hospital-level tenant scoping** for `HOSPITAL_ADMIN`, **server-derived reviewer identity** (preventing spoofed `reviewer_id`), and **frontend auth/route/logout integration** — without modifying existing database schemas, ML model artifacts, OR-Tools CP-SAT optimization, or LangGraph checkpointing.

- **Security Test Suite (`test_phase10_rbac_security.py`):** **30 / 30 PASSED** (using cryptographically signed ephemeral HS256 JWTs under `MEDORA_AUTH_REQUIRED=true`).
- **Frontend Build (`npm --prefix frontend run build`):** **PASSED** (`tsc -b && vite build`, 0 errors, `✓ built in 8.98s`).
- **Regression Suites:** `mediflow_orchestrator/tests` **14/14 OK**, `resource_optimization_engine/tests` **58/58 OK**.
- **Frontend Secret Scan:** **0** secrets or service-role keys in `frontend/dist/assets/*.js`.
- **Important Deployment Caveat:** `backend/.env` does **not yet contain** `SUPABASE_URL` or `SUPABASE_JWT_SECRET`, and `frontend/.env` does **not yet contain** `VITE_SUPABASE_URL` or `VITE_SUPABASE_ANON_KEY`. Until those values are supplied by the project owner, live Supabase Auth user-account login cannot run end-to-end against real Supabase Auth accounts, and the backend reports `auth_mode: "unconfigured_local_dev"` when started without those env vars. Setting `SUPABASE_URL` and/or `SUPABASE_JWT_SECRET` (or `MEDORA_AUTH_REQUIRED=true`) automatically enforces strict HTTP 401/403 authentication.

---

## 2. Authentication Architecture

Implemented in [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py) using already-installed **`PyJWT==2.10.1`** and **`cryptography==46.0.3`**:

- **Supported Algorithms:** `HS256` (via `SUPABASE_JWT_SECRET`) and `RS256` / `ES256` (via `PyJWKClient` fetching `{SUPABASE_URL}/auth/v1/.well-known/jwks.json` with 300s key caching).
- **Explicit Rejections (`HTTP 401`):**
  - Missing/empty `Authorization: Bearer <token>` header.
  - Malformed JWT strings.
  - Unsigned `alg="none"` or any unsupported algorithm.
  - Bad signature, wrong issuer (`iss`), wrong audience (`aud != "authenticated"`), or expired `exp` claim.
- **Authoritative Identity Lookup:**
  - When PostgreSQL is connected and `sub` is a valid UUID, queries `public.users` joined with `public.hospitals` on `auth_user_id = sub`.
  - Rejects deactivated users (`is_active = false`) with `HTTP 403`.
  - If no `public.users` row exists yet (and `MEDORA_REQUIRE_DB_USER` is false), falls back **strictly** to server-controlled `app_metadata.role` and `app_metadata.hospital_code` — **never** user-writable `user_metadata`. Unrecognized/missing roles default to least-privilege `VIEWER`.
- **Non-Trusted Client Fields:**
  - `reviewer_id` in approval/reject/escalate/cancel/replan bodies is ignored when authenticated and replaced by the verified `current_user.reviewer_identity` (`email` or `sub`).
  - Forged headers such as `X-Role: ADMIN` or `X-User-Role: ADMIN` are ignored.
- **Inter-Service Key Separation:**
  - Existing optional `X-API-Key` middleware remains available for non-Bearer inter-service calls and does not bypass JWT RBAC when `MEDORA_AUTH_REQUIRED=true`.
- **WebSocket Protection:**
  - `/ws/live` calls `authenticate_websocket(ws)` accepting `?token=` query param or `Authorization: Bearer` header.
  - Missing, invalid, or expired tokens close the socket immediately with RFC 6455 code **`1008`** (Policy Violation).

### Role Mapping (Preserves Existing `public.users.role` Schema)

| Existing DB `public.users.role` | Phase 10 RBAC Role | Hospital Scoping |
|---|---|---|
| `admin` | `ADMIN` | All hospitals |
| `hospital_staff`, `doctor` | `HOSPITAL_ADMIN` | Strictly own `hospital_code` (`403` otherwise) |
| `dispatcher`, `paramedic` | `DISPATCH_OPERATOR` | Operational intake & monitoring |
| `viewer` (or unknown/missing) | `VIEWER` | Read-only dashboard/reference info |

---

## 3. RBAC Permission Matrix

| Capability / Endpoint Group | Unauth | `VIEWER` | `DISPATCH_OPERATOR` | `HOSPITAL_ADMIN` | `ADMIN` |
|---|:---:|:---:|:---:|:---:|:---:|
| `GET /api/v1/health`, `GET /api/v1/auth/config` | 200 | 200 | 200 | 200 | 200 |
| `GET /api/v1/auth/me` | 401 | 200 | 200 | 200 | 200 |
| `GET /api/v1/dashboard/summary`, `/hospitals*`, `/ai/models/status`, `/ai/agents/status`, `/ai/validation/*` | 401 | 200 | 200 | 200 | 200 |
| `POST /api/v1/ai/hospital-intelligence`, `/ai/predictions/{general,icu,emergency-demand,compare,simulate}` | 401 | 200 | 200 | 200 | 200 |
| `GET /api/v1/emergencies`, `/emergencies/{id}` | 401 | 200 | 200 | Own hospital only | 200 |
| `POST /api/v1/emergencies`, `PATCH /api/v1/emergencies/{id}/status` | 401 | **403** | 201 / 200 | **403** | 201 / 200 |
| `POST /api/v1/ai/orchestrate`, `/ai/dispatch/recommend`, `/ai/optimization/batch`, `/ai/workflows/start` | 401 | **403** | 200 | **403** | 200 |
| `GET /api/v1/ai/executions`, `/ai/execution/{id}*`, `/ai/workflows/{id}*`, `/ai/approvals/pending`, `/ai/approvals/{id}` | 401 | **403** | 200 | Own hospital only (filtered) | 200 |
| `PATCH /api/v1/hospitals/{id}/status`, `PUT /api/v1/hospitals/{id}/resources` | 401 | **403** | **403** | **Own hospital only (`403` other)** | 200 |
| `POST /api/v1/ai/approvals/{id}/approve`, `/reject`, `/ai/workflows/{id}/resume`, `/ai/workflows/{wid}/approve` | 401 | **403** | **403** | **Own hospital only (`403` other)** | 200 |
| `POST /api/v1/ai/executions/{id}/replan` | 401 | **403** | **403** | **Own hospital only (`403` other)** | 200 |
| `POST /api/v1/ai/approvals/{id}/escalate`, `/ai/workflows/{id}/cancel`, `/ai/replanning/evaluate`, `/ai/escalations/{id}/actions`, `/ai/predictions/refresh` | 401 | **403** | **403** | **403** | 200 |
| `GET /api/v1/ai/db-health`, `/ai/persistence/{status,executions,forecasts,replanning-events}` | 401 | **403** | **403** | **403** | 200 |
| `WS /ws/live` | **1008** | Connected | Connected | Connected | Connected |

---

## 4. Files Created and Modified

### Created
- [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py) — Supabase JWT verification (`HS256`, `RS256`/`ES256` JWKS), `public.users` lookup, RBAC dependencies, hospital scoping, WebSocket authentication.
- [backend/.env.example](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/.env.example) — Template env file with placeholders (zero real credentials).
- [frontend/src/lib/auth.ts](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/lib/auth.ts) — Supabase Auth REST helpers using public anon key only, session storage & expiry helpers, `authHeaders()`, `buildAuthenticatedWsUrl()`, auth failure emitter, and `canAccessRoute()`.

### Modified
- [ai_engine_api/main.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/main.py) — Added `GET /api/v1/auth/config`, `GET /api/v1/auth/me`, wired `configure_user_db_engine`, protected all REST endpoints and `/ws/live`, enforced hospital scoping and authoritative server-derived `reviewer_id`.
- [frontend/.env.example](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/.env.example) — Added `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` placeholders (explicitly noting anon key only).
- [frontend/src/lib/api.ts](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/lib/api.ts) — Automatically attaches `Authorization: Bearer <token>` on API calls; emits `401` (session expired) and `403` (permission denied) notifications.
- [frontend/src/context/DataContext.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/context/DataContext.tsx) — Verifies stored tokens against `/api/v1/auth/me`, loads `/api/v1/auth/config`, provides `signIn`/`signUp`/`logout`, handles automatic session expiry and friendly auth notices.
- [frontend/src/pages/AuthPages.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AuthPages.tsx) — Replaced client-side fake login/register with real Supabase Auth calls + backend `/api/v1/auth/me` verification (preserving glassmorphism design & plain-English notices). Registration no longer lets users self-select privileged roles.
- [frontend/src/App.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/App.tsx) — Added `<ProtectedRoute>` guarding operational routes when `auth_required` is enabled and restricting routes by role when signed in.
- [frontend/src/components/SpatialShell.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/components/SpatialShell.tsx) — Role-filtered navigation, Admin View toggle restricted to `ADMIN` when signed in, authenticated user badge with role label, Sign Out button, and dismissible friendly auth notice banner.
- [frontend/src/pages/AgentActivityPage.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AgentActivityPage.tsx) — Uses `buildAuthenticatedWsUrl(WS_URL)` when opening `/ws/live`.

---

## 5. Security Test Results (30 / 30 PASSED)

Executed via `C:\Users\merwi\anaconda3\python.exe scratch\test_phase10_rbac_security.py` against `ai_engine_api.main:app` (`TestClient`) with isolated temp SQLite storage and zero mutations to live Supabase records:

| # | Test Scenario | Result | Observed Evidence |
|---|---|---|---|
| 0a | Public `/api/v1/health` | **PASS** | `HTTP 200` |
| 0b | Public `/api/v1/auth/config` (no secret leakage) | **PASS** | `HTTP 200`, `auth_required: true`, `auth_mode: "supabase_strict"` |
| 1 | Unauthenticated access on 18 protected endpoints | **PASS** | All 18 returned `HTTP 401` |
| 2 | Invalid JWT (wrong sig, `alg="none"`, wrong `iss`, wrong `aud`, malformed, empty) | **PASS** | All 6 returned `HTTP 401` |
| 3 | Expired JWT | **PASS** | `HTTP 401` (`"Session expired. Please sign in again."`) |
| 4 | `ADMIN` positive access (`/auth/me`, `/dashboard/summary`, `/ai/executions`, `/ai/persistence/executions`, `/hospitals/H001/status`) | **PASS** | All 5 returned `HTTP 200` |
| 5a–f | `HOSPITAL_ADMIN` (assigned `H001`) vs cross-hospital `H002` | **PASS** | Own `H001` status/execution `200`; `H002` status/resources/execution/reject all `403`; emergency registration & `db-health` `403` |
| 6a–b | `DISPATCH_OPERATOR` allowed register/read, denied approve/reject/escalate/hospital-edit/replan/db-health | **PASS** | Register `201`, read `200`; all 6 restricted ops `403` |
| 7a–b | `VIEWER` read-only access, denied mutations/executions/approvals/persistence | **PASS** | Dashboard/hospitals/emergencies `200`; all 6 restricted ops `403` |
| 8a | Forged `user_metadata.role = "ADMIN"` ignored | **PASS** | Defaulted to `VIEWER` → `HTTP 403` |
| 8b | Forged `X-Role: ADMIN` header ignored | **PASS** | `HTTP 403` |
| 8c | Spoofed `reviewer_id: "SPOOFED-FAKE-DOCTOR"` overwritten | **PASS** | Recorded `reviewer_id = "admin@medora.test"` |
| 8d | Deactivated `public.users` row (`is_active=false`) | **PASS** | `HTTP 403` |
| 9a–c | WebSocket `/ws/live` without token / invalid / expired JWT | **PASS** | Closed with code `1008` |
| 9d | WebSocket `/ws/live` with valid JWT | **PASS** | Accepted; sent `role: "DISPATCH_OPERATOR"` |
| 10 | `HOSPITAL_ADMIN` `/ai/approvals/pending` hospital scoping | **PASS** | `HTTP 200`; `EXEC-TEST-H002` not leaked |

> **Honesty Note:** All 30 tests above used cryptographically valid ephemeral HS256 JWTs signed in-process. Live end-to-end login with real Supabase Auth user passwords and browser cookie/redirect clicking have **not yet been verified** because (a) `SUPABASE_URL`, `SUPABASE_JWT_SECRET`, and `VITE_SUPABASE_ANON_KEY` are not yet set in `.env`, and (b) Chrome remote debugging is unavailable on this host.

---

## 6. Remaining Vulnerabilities & Production Blockers

1. **Missing Supabase Auth Env Config (Blocker for Production Auth):**
   - Add to `backend/.env`: `SUPABASE_URL`, `SUPABASE_JWT_SECRET` (or rely on JWKS via `SUPABASE_URL`), `MEDORA_AUTH_REQUIRED=true`.
   - Add to `frontend/.env`: `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY` (**anon key only**).
   - Provision real user rows in `public.users` matching Supabase Auth `auth.users.id` UUIDs (with accurate `role` and `hospital_id` for `hospital_staff`/`doctor`).
   - Consider setting `MEDORA_REQUIRE_DB_USER=true` in production so every JWT must match an active `public.users` row.
2. **WebSocket Query-Parameter Token Visibility:**
   - Standard browser `WebSocket` API cannot send custom `Authorization` headers, so `?token=<jwt>` is used. In production behind a reverse proxy/load balancer, configure access logs to strip query strings on `/ws/live` to avoid logging JWTs.
3. **Existing `ai_hospital_forecasts` Duplicates (Unchanged per Rules):**
   - 50 duplicate `general_beds` rows from an earlier pre-bulk timeout remain untouched pending user approval.
4. **Refresh Token Flow:**
   - `frontend/src/lib/auth.ts` stores `refreshToken` but does not yet automatically exchange it before `expiresAtMs`; instead, users are cleanly logged out with a friendly session-expired notice.

---

## 7. Production Readiness Assessment

- **Code & Architecture:** **Ready for Supabase Auth Activation.** All critical REST endpoints and `/ws/live` enforce JWT signature, issuer, audience, expiration, role membership, hospital scoping, and server-derived reviewer attribution.
- **Deployment Verdict:** **Not yet live-enforced** until `SUPABASE_URL` / `SUPABASE_JWT_SECRET` / `VITE_SUPABASE_ANON_KEY` are added to `.env` and `MEDORA_AUTH_REQUIRED=true` is enabled, followed by live account sign-in testing.
