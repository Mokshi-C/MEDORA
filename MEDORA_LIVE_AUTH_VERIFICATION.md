# MEDORA – Live Authentication Configuration & Verification Report

**Date:** 2026-12-30 (IST) / 2026-12-29 (UTC)
**Project:** `C:\Users\merwi\OneDrive\Desktop\mediflow`
**Live AI Engine:** `http://127.0.0.1:8000` (`PID 55796`, Python `3.13.9`, `MEDORA_USE_PG_CHECKPOINTER=true`)
**Supabase Project:** `https://kmngxhhkpjkojbraymeg.supabase.co`

---

## 1. Honest Status Summary

| Category | Status | Evidence |
|---|:---:|---|
| 1. Backend & frontend env audit | **DONE** | Discovered `DATABASE_URL`/`DIRECT_URL` only; derived project ref cleanly; **no** `VITE_SUPABASE_ANON_KEY` or `SUPABASE_JWT_SECRET` present anywhere in workspace. |
| 2. Enable `MEDORA_AUTH_REQUIRED=true` | **DONE & LIVE** | Appended to `backend/.env`; live server restarted (`PID 55796`). |
| 3. Supabase JWT signing method | **DONE & LIVE (ES256 JWKS)** | Live JWKS endpoint returned **`HTTP 200`**, EC P-256 **`ES256`** key (`kid=160a7985-b126-4c46-8857-7ea04b141bf0`). Legacy `SUPABASE_JWT_SECRET` is not needed for ES256 verification. |
| 4. Frontend public anon key config | **PARTIAL (BLOCKED)** | `VITE_SUPABASE_URL` configured in `frontend/.env`. **`VITE_SUPABASE_ANON_KEY` is still MISSING** (must be copied by project owner from Supabase Dashboard → Project Settings → API Keys). Never invented or substituted. |
| 5. Backend restarted in strict mode | **DONE & LIVE** | `PID 55796` running on `http://127.0.0.1:8000`. |
| 6. `/api/v1/auth/config` reports configured | **PASS (LIVE)** | `{"auth_required": true, "auth_mode": "supabase_strict", "supabase_configured": true, "hs256_configured": false, "jwks_configured": true, "issuer_enforced": true}` |
| 7. Real Supabase login & logout | **BLOCKED** | Requires `VITE_SUPABASE_ANON_KEY` AND real accounts in `auth.users` (currently **`0` rows** in `auth.users`). |
| 8. Real Supabase JWT via `/api/v1/auth/me` | **BLOCKED (positive) / PASS (negative)** | Negative forged `ES256` (with real `kid`), expired `ES256`, forged `HS256`, `alg=none`, and malformed tokens all return **`HTTP 401`** live. Positive verification awaits a real Supabase-issued JWT. |
| 9. All 4 roles with real Supabase Auth accounts | **BLOCKED** | `auth.users` currently has **`0` accounts** (`public.users` has `280` synthetic `@mediflow-demo.local` profile rows kept separate from `auth.users`). |
| 10. Hospital-specific access restrictions | **PASS (isolated) / BLOCKED (live JWT)** | Verified `30/30` in `test_phase10_rbac_security.py` with ephemeral HS256 JWTs; live Supabase-issued account test awaits real accounts. |
| 11. Approval & rejection permissions | **PASS (isolated) / BLOCKED (live JWT)** | Verified in `test_phase10_rbac_security.py`; live Supabase-issued account test awaits real accounts. |
| 12. Authenticated WebSocket `/ws/live` | **PASS (reject) / BLOCKED (accept)** | Live server rejects unauthenticated & forged-ES256 WS handshakes (`HTTP 403` pre-accept reject). Live authenticated WS accept awaits a real Supabase-issued JWT. |
| 13. Expired sessions & invalid tokens | **PASS (LIVE)** | All invalid/forged/expired/unsigned tokens rejected with **`HTTP 401`**. |
| 14. Zero exposed credentials | **PASS** | `0` secrets, DB URLs, JWT secrets, or service-role keys in `frontend/dist/assets/*.js` or `/api/v1/auth/config`. |

---

## 2. Live Supabase Discovery (Read-Only)

Executed via `scratch/probe_supabase_auth_live.py` and `scratch/test_live_jwks_es256.py` (no secrets printed, no DB writes):

- **Derived `SUPABASE_URL`:** `https://kmngxhhkpjkojbraymeg.supabase.co`
- **Live JWKS Endpoint:** `https://kmngxhhkpjkojbraymeg.supabase.co/auth/v1/.well-known/jwks.json` → **`HTTP 200`**
  - `key_count`: `1`
  - `kty`: `EC`, `alg`: **`ES256`**, `crv`: `P-256`, `use`: `sig`, `kid`: `160a7985-b126-4c46-8857-7ea04b141bf0`
  - Verified `PyJWKClient` parses the live EC P-256 key as `ECPublicKey` and cryptographically rejects a forged `ES256` JWT carrying that exact real `kid` (`HTTP 401`).
- **`public.users` Role Distribution (280 total synthetic rows, 0 real Auth accounts):**
  - `admin`: 2 (`hospital = None`)
  - `dispatcher`: 12 (`hospital = None`)
  - `doctor`: 100 (2 per hospital × 50)
  - `hospital_staff`: 100 (2 per hospital × 50)
  - `paramedic`: 60 (1–2 per hospital)
  - `viewer`: 6 (`hospital = None`)
- **`auth.users` Count:** **`0`** (Member 2's `import_synthetic_data.py` explicitly kept synthetic `@mediflow-demo.local` profiles out of `auth.users`).

---

## 3. Configuration Changes Applied

### `backend/.env` (appended only — existing DB lines preserved verbatim)
```env
SUPABASE_URL=https://kmngxhhkpjkojbraymeg.supabase.co
SUPABASE_JWT_ISSUER=https://kmngxhhkpjkojbraymeg.supabase.co/auth/v1
SUPABASE_JWT_AUDIENCE=authenticated
MEDORA_AUTH_REQUIRED=true
```
- **Why no `SUPABASE_JWT_SECRET`?** This project signs Auth JWTs asymmetrically with **`ES256`**. Our [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py) verifies them natively via public JWKS (`{SUPABASE_URL}/auth/v1/.well-known/jwks.json`).

### `frontend/.env` (appended only — existing API/WS lines preserved verbatim)
```env
VITE_SUPABASE_URL=https://kmngxhhkpjkojbraymeg.supabase.co
```
- **Still needed (owner action):** `VITE_SUPABASE_ANON_KEY=<your-public-anon-or-publishable-key>` (never `service_role`!).

---

## 4. Live Server Verification Evidence (`10 / 10 PASSED`)

Executed against the **live running server** `http://127.0.0.1:8000` (`PID 55796`) via `scratch/verify_live_auth_strict.py`:

| # | Live Check | Result | Output |
|---|---|---|---|
| 1 | `GET /api/v1/health` (public) | **PASS** | `HTTP 200`, `ortools=True`, `langgraph=True`, `models=3` |
| 2 | `GET /api/v1/auth/config` (public, no secrets) | **PASS** | `HTTP 200`, `auth_required=true`, `auth_mode="supabase_strict"`, `jwks_configured=true`, `issuer_enforced=true` |
| 3 | Unauthenticated requests across 18 protected endpoints | **PASS** | All **18/18** returned **`HTTP 401`** |
| 4 | `GET /api/v1/auth/me` with forged `ES256` (real `kid`) | **PASS** | `HTTP 401` (`"Invalid authentication token."`) |
| 5 | `GET /api/v1/auth/me` with expired forged `ES256` | **PASS** | `HTTP 401` (`"Invalid authentication token."`) |
| 6 | `GET /api/v1/auth/me` with forged `HS256` | **PASS** | `HTTP 401` (`"Invalid authentication token."`) |
| 7 | `GET /api/v1/auth/me` with `alg="none"` | **PASS** | `HTTP 401` (`"Unsupported authentication token algorithm."`) |
| 8 | `GET /api/v1/auth/me` with malformed JWT | **PASS** | `HTTP 401` (`"Invalid authentication token."`) |
| 9 | Live `WS /ws/live` without token | **PASS** | Handshake rejected (`HTTP 403` pre-accept) |
| 10 | Live `WS /ws/live?token=<forged_ES256>` | **PASS** | Handshake rejected (`HTTP 403` pre-accept) |

### Frontend Build & Secret Scan
- **`npm --prefix frontend run build`:** **PASSED** (`tsc -b && vite build`, `0` errors, `✓ built in 8.12s`, `dist/assets/index-ydaTiDsq.js`).
- **Dist Bundle Secret Scan:** **0 matches** for `SERVICE_ROLE`, `SUPABASE_JWT_SECRET`, `DATABASE_URL`, `DIRECT_URL`, `pg8000`, `pooler.supabase.com`, `sbp_`, or embedded JWTs (`eyJhbGci`).

---

## 5. Exact Steps Remaining for Full Live 4-Role Sign-In Verification

1. **Add public anon/publishable key to `frontend/.env`:**
   - Open Supabase Dashboard → Project `kmngxhhkpjkojbraymeg` → **Settings → API Keys**.
   - Copy the **anon / publishable** key (starts with `sb_publishable_...` or `eyJ...` with `"role":"anon"`). **Do NOT copy `service_role` or `sb_secret_...`.**
   - Append to `frontend/.env`:
     ```env
     VITE_SUPABASE_ANON_KEY=<your-public-anon-key>
     ```
   - Restart the Vite dev server (and rebuild `frontend`).
2. **Create 4 real test users in Supabase Auth** (Dashboard → Authentication → Users → Add User, auto-confirm email) — one for each role:
   - `ADMIN` (role `admin`, `hospital_id = NULL`)
   - `HOSPITAL_ADMIN` (role `hospital_staff`, `hospital_id = H001 UUID`)
   - `DISPATCH_OPERATOR` (role `dispatcher`, `hospital_id = NULL`)
   - `VIEWER` (role `viewer`, `hospital_id = NULL`)
3. **Link each Auth user's UUID into `public.users`** (either update a test row or insert 4 dedicated test rows with `auth_user_id = <auth.users.id>`), and optionally set `MEDORA_REQUIRE_DB_USER=true` in `backend/.env`.
4. **Run the live 4-role test script** (real password sign-in via `/auth/v1/token?grant_type=password` → `/api/v1/auth/me`, cross-hospital `H001`/`H002` `403`, approval/rejection `403`, authenticated `WS /ws/live` accept, and logout/session-expiry check).

---

## 6. Database & AI Preservation Guarantee

- **Zero records modified or deleted** in Supabase PostgreSQL (`16` tables, `5,436` original Member 2 rows, `ai_executions`, `ai_hospital_forecasts` including the 50 pre-existing duplicates, `replanning_events`, `lg_checkpoints`, `lg_checkpoint_writes`).
- **All 4 ML model entries, OR-Tools CP-SAT, and LangGraph PostgreSQL checkpointing remain intact and healthy** (`GET /api/v1/health` → `ortools_available=true`, `langgraph_available=true`, `models_loaded_count=3`).

## 7. Remaining Limitations

- Live password sign-in, logout, positive `/api/v1/auth/me` with a real Supabase JWT, and live 4-role RBAC/hospital-isolation/WS-accept tests are **unverified** until `VITE_SUPABASE_ANON_KEY` and the 4 `auth.users` accounts are provisioned.
- Because `MEDORA_AUTH_REQUIRED=true` is now **active** on port `8000`, the frontend UI will redirect to `/login` and require real Supabase sign-in once the Vite dev server refreshes — which is the intended secure behavior.
