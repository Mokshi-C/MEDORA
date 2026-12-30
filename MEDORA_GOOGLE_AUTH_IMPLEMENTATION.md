# MEDORA – Google Identity Services Authentication Report

**Date:** 2026-12-30 (IST)
**Project:** `C:\Users\merwi\OneDrive\Desktop\mediflow`
**Scope:** Backend Google ID token verification (`google-auth`), `POST /api/v1/auth/google`, `POST /api/v1/auth/logout`, MEDORA application JWT + `HttpOnly` cookie session, additive `public.users` SQLAlchemy model & Alembic migration, and **minimal** `Continue with Google` button on the existing Login page without altering anything else.

---

## 1. Backend Audit Summary (Reused Existing Architecture)

| Existing Component | Reused File | Notes |
|---|---|---|
| FastAPI server | [ai_engine_api/main.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/main.py) | Extended with `POST /api/v1/auth/google` and `POST /api/v1/auth/logout`; existing routes & CORS (`allow_credentials=True`) preserved. |
| Auth & JWT module | [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py) | Extended cleanly to verify **both** MEDORA app JWTs (`JWT_SECRET_KEY`, `iss="medora-api"`, `aud="medora-web"`) **and** Supabase ES256/HS256 JWTs. Supports `Authorization: Bearer` header AND `HttpOnly` cookie (`medora_access_token`). |
| PostgreSQL engine | [ai_engine_api/pg_persistence.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/pg_persistence.py) | Reused via `configure_user_db_engine(lambda: _pg_persistence.engine)` (`pg8000`, SSL). **Zero duplicate DB connections.** |
| SQLAlchemy User model | [backend/app/models/user.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/app/models/user.py) | Extended with 4 additive columns (`google_sub`, `avatar_url`, `auth_provider`, `last_login_at`). Existing `role` enum and constraints preserved. |
| Alembic migration | [a3e8c1f40b21_add_google_auth_columns_to_users.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py) | Revises `9d4f7c2b1e08`. **NOT applied to Supabase yet** — awaits your explicit approval! |
| Dependencies | [backend/requirements.txt](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/requirements.txt) | Installed & pinned **`google-auth==2.63.7`** in `C:\Users\merwi\anaconda3\python.exe`. |

---

## 2. API Documentation

### `GET /api/v1/auth/config` *(Public)*
Returns non-sensitive discovery metadata (zero secrets):
```json
{
  "auth_required": true,
  "auth_mode": "supabase_strict",
  "supabase_configured": true,
  "jwks_configured": true,
  "issuer_enforced": true,
  "google_configured": true,
  "google_client_id": "<public-client-id-if-configured>"
}
```

### `POST /api/v1/auth/google` *(Public — verifies Google ID token)*
Request:
```json
{ "credential": "<GOOGLE_ID_TOKEN>" }
```
Server validation:
1. Official `google.oauth2.id_token.verify_oauth2_token(..., audience=GOOGLE_CLIENT_ID)`.
2. Validates cryptographic signature, `aud == GOOGLE_CLIENT_ID`, `iss` in `("accounts.google.com", "https://accounts.google.com")`, `exp`, and `email_verified === true`.
3. Upserts user in `public.users` keyed by unique `google_sub`:
   - **New user:** always assigned least-privilege **`viewer`** role (never `admin`), `auth_provider='google'`.
   - **Existing user:** updates `full_name`, `avatar_url`, `last_login_at`; preserves existing DB `role`. Rejects deactivated accounts (`403`) and conflicting `google_sub` for same email (`409`).
4. Issues signed MEDORA JWT (`JWT_SECRET_KEY`, `JWT_ALGORITHM=HS256`, `JWT_ACCESS_TOKEN_EXPIRE_MINUTES=60`), sets `HttpOnly; SameSite=Lax; Secure=<COOKIE_SECURE>` cookie `medora_access_token`, and returns:
```json
{
  "access_token": "<medora-jwt>",
  "token_type": "bearer",
  "expires_in": 3600,
  "user": {
    "user_id": "<uuid>",
    "email": "user@gmail.com",
    "full_name": "Full Name",
    "role": "VIEWER",
    "hospital_code": null,
    "avatar_url": "https://lh3.googleusercontent.com/...",
    "auth_provider": "google",
    "auth_source": "google_jwt+db_user"
  }
}
```

### `POST /api/v1/auth/logout` *(Public)*
Clears the `medora_access_token` `HttpOnly` cookie and returns `{ "status": "OK", "message": "Signed out." }`.

### `GET /api/v1/auth/me` *(Protected — Bearer OR HttpOnly cookie)*
Returns the verified `user` profile dictionary, or `HTTP 401` if unauthenticated/expired/invalid.

---

## 3. Proposed Safe Database Migration (Awaiting Approval)

File: [alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py)

Adds **only 4 additive columns** to `public.users` (preserves all 280 existing rows):
- `google_sub VARCHAR(128) NULL UNIQUE` (`uq_users_google_sub`, `ix_users_google_sub`)
- `avatar_url VARCHAR(512) NULL`
- `auth_provider VARCHAR(32) NOT NULL DEFAULT 'supabase'` (`ix_users_auth_provider`)
- `last_login_at TIMESTAMPTZ NULL`

To apply **only after you approve**:
```powershell
& "C:\Users\merwi\anaconda3\python.exe" -m alembic -c alembic.ini upgrade a3e8c1f40b21
```
Until this migration is applied, `POST /api/v1/auth/google` safely refuses to write with `HTTP 503` (`"Google authentication database migration (a3e8c1f40b21) has not been applied yet."`).

---

## 4. Login Page Changes (Nothing Else Affected)

In [frontend/src/pages/AuthPages.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AuthPages.tsx):
- **Kept 100% unchanged:** 3D hospital image, glassmorphism card, layout, top bar, Welcome Back heading, secure access banner, email & password inputs, Remember me, Forgot password?, Enter Command Centre button, Register link.
- **Added only:** a subtle `"or"` divider + official Google Identity Services **`Continue with Google`** button (multicolor Google logo, loading state, error state, redirect to `/command-centre`).
- [frontend/index.html](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/index.html): added `https://accounts.google.com/gsi/client`.
- [frontend/src/components/SpatialShell.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/components/SpatialShell.tsx): renders the user's circular Google profile picture (`avatarUrl`) next to their name when signed in.

---

## 5. Automated Test Results

### A. Google Auth Phase 8 Suite (`test_google_auth_phase8.py`): **11 / 11 PASSED**
*(Mocks Google's network signature verifier + uses in-memory `public.users` engine; zero live Supabase mutations.)*

| # | Test | Result | Evidence |
|---|:---|:---:|---|
| 0 | `/auth/config` reports `google_configured=true` (zero secrets) | **PASS** | `HTTP 200` |
| 1 | New Google user registration → `VIEWER` + `HttpOnly` cookie + JWT | **PASS** | `HTTP 200`, `role=VIEWER`, `httponly=True`, `samesite=lax` |
| 2 | Existing Google user login updates name/avatar/`last_login_at` & preserves DB role | **PASS** | `HTTP 200`, `role=HOSPITAL_ADMIN`, `users=1` |
| 3 | Invalid Google tokens (plain ID / bad sig / unverified email) | **PASS** | All `HTTP 401` |
| 4 | Expired Google token | **PASS** | `HTTP 401` |
| 5 | Incorrect Google token audience | **PASS** | `HTTP 401` |
| 6 | Duplicate login idempotent + conflicting `google_sub` for same email | **PASS** | Dup `200` (`rows=1`), conflict `409` |
| 7 | Database connection failure | **PASS** | Clean `HTTP 503` (no traceback/secrets) |
| 8 | Valid MEDORA JWT verified; expired & tampered JWTs rejected | **PASS** | Both `HTTP 401` |
| 9 | Protected dashboard via Bearer & `HttpOnly` cookie; `VIEWER` denied `POST` | **PASS** | Bearer `200`, dashboard `200`, cookie `200`, `POST` `403` |
| 10 | `POST /api/v1/auth/logout` clears cookie → `/auth/me` returns `401` | **PASS** | Logout `200`, after `401` |

### B. Regression & Build Results
- **Phase 10 RBAC Regression (`test_phase10_rbac_security.py`):** **30 / 30 PASSED** (`exit 0`, zero regressions).
- **Frontend Production Build (`npm --prefix frontend run build`):** **PASSED** (`tsc -b && vite build`, `0` errors, `✓ built in 29.39s`, `dist/assets/index-DCYvQVx2.js`).

---

## 6. Manual Setup Instructions (Required for Live Google Sign-In)

1. **Create a Google OAuth 2.0 Web Client ID** in Google Cloud Console:
   - APIs & Services → Credentials → **Create Credentials → OAuth client ID → Web application**.
   - **Authorized JavaScript origins:**
     - `http://localhost:5173`
     - `http://127.0.0.1:5173`
     - *(plus your production HTTPS domain)*
   - Copy the **Client ID** (`...apps.googleusercontent.com`). **No client secret is needed** for GIS ID-token flow.
2. **Add env vars (never commit `.env`):**
   - [backend/.env](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/.env):
     ```env
     GOOGLE_CLIENT_ID=<your-client-id>.apps.googleusercontent.com
     JWT_SECRET_KEY=<generate-long-random-secret>
     JWT_ALGORITHM=HS256
     JWT_ACCESS_TOKEN_EXPIRE_MINUTES=60
     COOKIE_SECURE=false   # set true in HTTPS production
     ```
   - [frontend/.env](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/.env):
     ```env
     VITE_GOOGLE_CLIENT_ID=<your-client-id>.apps.googleusercontent.com
     ```
3. **Approve & apply migration `a3e8c1f40b21`** to Supabase PostgreSQL so `google_sub`, `avatar_url`, `auth_provider`, and `last_login_at` exist on `public.users`.
4. **Restart** both the FastAPI AI Engine (`8000`) and Vite frontend (`5173`), click **Continue with Google** on `http://localhost:5173/login`, and sign in with a real Google account.

> **Honest Completion Status:** Implementation and automated mock-verifier tests (`11/11`) are complete. **Live Google Sign-In is NOT yet verified** because (a) `GOOGLE_CLIENT_ID`, `JWT_SECRET_KEY`, and `VITE_GOOGLE_CLIENT_ID` are not yet provided, (b) migration `a3e8c1f40b21` awaits your approval before altering Supabase, and (c) an actual Google account has not yet signed in.
