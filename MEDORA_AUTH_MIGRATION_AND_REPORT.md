# MEDORA – Production Authentication, Migration Review & Bucket Plan

**Date:** 2026-12-30 (IST)
**Project:** `C:\Users\merwi\OneDrive\Desktop\mediflow`
**Current Live Supabase Revision:** `9d4f7c2b1e08` (unchanged — **no migration applied yet**)
**Proposed Additive Revision:** `a3e8c1f40b21` (`alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py`)

---

## 1. Existing Architecture Discovered & Reused

- **FastAPI Backend:** [ai_engine_api/main.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/main.py) (reused, zero duplicate backend).
- **Auth & RBAC Engine:** [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py) (extended with Argon2id registration/login, Google GIS verification, MEDORA JWT, `HttpOnly` cookie session, and preserved Supabase ES256/HS256 JWKS + RBAC).
- **Password Hashing:** Reused existing Argon2id `PasswordHasher` (`time_cost=2, memory_cost=65536, parallelism=2`) in [ai_engine_api/security.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/security.py).
- **Database Engine:** Reused existing `postgresql+pg8000` SQLAlchemy engine via `configure_user_db_engine(lambda: _pg_persistence.engine)`.
- **User Model:** Extended [backend/app/models/user.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/app/models/user.py) (no table recreation).
- **Supabase Storage Audit:** `storage.buckets` currently contains **`0` buckets**.

---

## 2. Mock Data Removed

- Removed `sessionUserOverride` / `setSessionUser` fallback state from [frontend/src/context/DataContext.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/context/DataContext.tsx) so `sessionUser` derives **exclusively** from verified backend JWT/`HttpOnly` cookie sessions (`authSession`).
- Replaced mock/demo placeholders in [frontend/src/pages/AuthPages.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AuthPages.tsx) (`Dr. Ananya Rao`, `clinician@hospital.org`) with empty defaults and generic placeholders (`Enter your full name`, `Enter your email`).
- Zero hardcoded demo users, emails, or passwords anywhere in the login/register flow.

---

## 3. API Endpoints Implemented

| Method | Path | Auth | Behavior & Status Codes |
|---|---|---|---|
| `GET` | `/api/v1/auth/config` | Public | Returns `{ auth_required, auth_mode, local_auth_configured, google_configured, google_client_id, ... }` (zero secrets). |
| `POST` | `/api/v1/auth/register` | Public | Validates name, email, strong password (8+ chars, upper/lower/number), `confirm_password`. Hashes with **Argon2id**. Assigns default **`VIEWER`** role (ignores any client `role`). Blocks duplicate emails (`409`). Issues MEDORA JWT + `HttpOnly; SameSite=Lax` cookie (`201`). |
| `POST` | `/api/v1/auth/login` | Public | Constant-time Argon2id verification against `public.users.password_hash`. Rejects wrong password or Google-only account (`401`, generic message) and deactivated users (`403`). Updates `last_login_at`, preserves DB role, issues JWT + `HttpOnly` cookie (`200`). |
| `POST` | `/api/v1/auth/google` | Public | Verifies Google ID token (`google-auth`, `aud == GOOGLE_CLIENT_ID`, `iss`, `exp`, `email_verified`). Upserts by unique `google_sub` (`VIEWER` for new users, preserves role for existing, `409` on conflicting `google_sub`). Issues JWT + `HttpOnly` cookie (`200`). |
| `POST` | `/api/v1/auth/logout` | Public | Clears `medora_access_token` `HttpOnly` cookie (`200`). |
| `GET` | `/api/v1/auth/me` | Protected | Accepts `Authorization: Bearer <jwt>` OR `HttpOnly` cookie. Returns verified user profile (`200`) or `401`. |

---

## 4. Migration Review Plan — Revision `a3e8c1f40b21` (**PENDING APPROVAL**)

**Pre-Flight Read-Only Verification on Live Supabase PostgreSQL:**
- Current `alembic_version`: **`9d4f7c2b1e08`**
- Existing `public.users` rows: **`280`** (will be 100% preserved)
- Duplicate `lower(email)`: **`0`**
- Duplicate `auth_user_id`: **`0`**

**Exact Additive Changes ([a3e8c1f40b21_add_google_auth_columns_to_users.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py)):**
- `password_hash VARCHAR(255) NULL` *(nullable for Google-only users)*
- `google_sub VARCHAR(128) NULL UNIQUE` (`uq_users_google_sub`, `ix_users_google_sub`)
- `avatar_url VARCHAR(512) NULL`
- `auth_provider VARCHAR(32) NOT NULL DEFAULT 'supabase'` (`ix_users_auth_provider`)
- `last_login_at TIMESTAMPTZ NULL`
- Fully reversible `downgrade()` drops only these 5 columns & 2 indexes + 1 constraint.

**Backup Command (run BEFORE approving migration):**
```powershell
& "C:\Users\merwi\anaconda3\python.exe" -c "import gzip,json,sys; sys.path.insert(0,'.'); from sqlalchemy import text; from ai_engine_api.pg_persistence import resolve_database_url; from mediflow_orchestrator.pg8000_checkpointer import build_pg8000_engine; e=build_pg8000_engine(resolve_database_url(), ssl_ca_path='backend/certificates/prod-ca-2021.crt'); rows=[dict(r) for r in e.connect().execute(text('SELECT * FROM public.users')).mappings().all()]; gzip.open('users_backup_pre_a3e8c1f40b21.json.gz','wt',encoding='utf-8').write(json.dumps(rows,default=str)); print('Backed up',len(rows),'rows')"
```

**Apply Command (ONLY after your explicit approval):**
```powershell
& "C:\Users\merwi\anaconda3\python.exe" -m alembic -c alembic.ini upgrade a3e8c1f40b21
```

---

## 5. Supabase Storage Bucket Plan: `medora-user-avatars` (**PENDING APPROVAL**)

Current `storage.buckets` count: **`0`** (no existing bucket to reuse).

Run in Supabase SQL Editor (after approval) to create a **private** avatar bucket with strict MIME/size limits and per-user folder RLS:

```sql
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
  'medora-user-avatars',
  'medora-user-avatars',
  false,
  2097152, -- 2 MB
  ARRAY['image/jpeg', 'image/png', 'image/webp']
)
ON CONFLICT (id) DO NOTHING;

-- Users can only upload/update/read/delete inside their own folder: <auth_uid>/avatar.*
CREATE POLICY "Users read own avatar" ON storage.objects
  FOR SELECT TO authenticated
  USING (bucket_id = 'medora-user-avatars' AND (storage.foldername(name))[1] = auth.uid()::text);

CREATE POLICY "Users upload own avatar" ON storage.objects
  FOR INSERT TO authenticated
  WITH CHECK (bucket_id = 'medora-user-avatars' AND (storage.foldername(name))[1] = auth.uid()::text);

CREATE POLICY "Users update own avatar" ON storage.objects
  FOR UPDATE TO authenticated
  USING (bucket_id = 'medora-user-avatars' AND (storage.foldername(name))[1] = auth.uid()::text)
  WITH CHECK (bucket_id = 'medora-user-avatars' AND (storage.foldername(name))[1] = auth.uid()::text);

CREATE POLICY "Users delete own avatar" ON storage.objects
  FOR DELETE TO authenticated
  USING (bucket_id = 'medora-user-avatars' AND (storage.foldername(name))[1] = auth.uid()::text);
```

---

## 6. Files Created & Modified

- **Created:** [MEDORA_AUTH_MIGRATION_AND_REPORT.md](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/MEDORA_AUTH_MIGRATION_AND_REPORT.md)
- **Modified:**
  - [backend/app/models/user.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/backend/app/models/user.py)
  - [alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/alembic/versions/a3e8c1f40b21_add_google_auth_columns_to_users.py)
  - [ai_engine_api/auth.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/auth.py)
  - [ai_engine_api/main.py](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/ai_engine_api/main.py)
  - [frontend/src/lib/auth.ts](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/lib/auth.ts)
  - [frontend/src/context/DataContext.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/context/DataContext.tsx)
  - [frontend/src/pages/AuthPages.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AuthPages.tsx)

---

## 7. Automated Verification Results

- **Production Auth Suite (`test_production_auth_phase8.py`):** **`13 / 13 PASSED`** (`exit 0`, isolated in-memory `public.users` engine):
  1. New email/password registration (`201`, Argon2id `$argon2id$`, `VIEWER`, spoofed `role="ADMIN"` ignored, `HttpOnly` cookie)
  2. Duplicate email registration blocked (`409`, case-insensitive)
  2b. Weak password & confirm mismatch rejected (`422`)
  3. Incorrect password login rejected (`401`)
  4. Correct password login (`200`, JWT + cookie)
  5. Google first-time registration (`200`, `VIEWER`, `password_hash=NULL`)
  6. Google returning user updates profile & preserves DB role (`HOSPITAL_ADMIN`)
  7. Duplicate `google_sub` idempotent & conflicting `google_sub` blocked (`409`)
  8. Session persistence across `HttpOnly` cookie & `Authorization: Bearer` (`200`)
  9. Logout clears `HttpOnly` cookie → subsequent `/auth/me` returns `401`
  10. Protected routes enforce RBAC (`VIEWER` read `200`, write/admin `403`)
  11. Existing DB role preserved on password login (`DISPATCH_OPERATOR`)
  12. Google-only account (`password_hash=NULL`) rejected on password login (`401`)
- **Phase 10 RBAC Regression (`test_phase10_rbac_security.py`):** **`30 / 30 PASSED`** (`exit 0`)
- **Frontend Production Build (`npm --prefix frontend run build`):** **PASSED** (`tsc -b && vite build`, `0` errors, `✓ built in 9.52s`, `dist/assets/index-5eNXsi8f.js`).

---

## 8. Remaining Approvals & Setup

1. **Approve running migration `a3e8c1f40b21`** on live Supabase PostgreSQL (until then, `/register`, `/login`, and `/google` safely return `HTTP 503` without touching `public.users`).
2. **Approve creating private Storage bucket `medora-user-avatars`** with the RLS SQL above.
3. **Confirm Google Cloud Console Authorized JavaScript origins** include `http://localhost:5174`, `http://127.0.0.1:5174`, `http://localhost:5173`, and `http://127.0.0.1:5173`.
4. **Honest Note:** Live end-to-end DB registration/login & real Google account sign-in have **not yet been claimed or tested against live Supabase** because migration `a3e8c1f40b21` awaits your explicit approval.
