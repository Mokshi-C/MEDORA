# Supabase Auth Compatibility Guide (`users.csv`)

> **Important:** The backend **does not** store passwords and **does not** implement custom JWT authentication yet. All 280 rows in `import_ready/users.csv` are **synthetic development/scenario profiles only** — they are **not** real authenticated Supabase Auth accounts.

---

## 1. Current Backend Inspection Findings

Inspected `backend/app/models/user.py` and `backend/app/`:

- **Table:** `public.users`
- **Auth link column:** `auth_user_id UUID NOT NULL UNIQUE INDEX`
- **Password columns:** None (intentionally excluded for Supabase Auth).
- **Foreign key:** There is currently **no database FK** from `public.users.auth_user_id` to `auth.users(id)`. This means `users.csv` can be loaded into a staging/development database without failing FK checks against `auth.users`, **but those synthetic UUIDs will NOT be able to sign in**.
- **Current auth middleware:** Not yet implemented in `backend/app/`. When added later, FastAPI must validate real Supabase Auth JWTs and resolve the authenticated caller by `sub == users.auth_user_id`. Never bypass JWT validation or accept synthetic `auth_user_id` values as authenticated credentials.

---

## 2. How to Handle Synthetic `auth_user_id` Values

| Environment | Recommended Handling |
| --- | --- |
| **Local / Offline Testing / AI Simulation** | Use `users.csv` as-is for referential integrity (`emergencies.reported_by_user_id`, `ambulances.assigned_paramedic_id`, `hospital_responses.responded_by_user_id`, `audit_logs.actor_user_id`). |
| **Shared Dev / Demo Supabase Project** | Keep synthetic rows tagged with `@mediflow-demo.local` emails. **Do NOT** insert fake records into `auth.users` via SQL. Only create real interactive login accounts through the Supabase Auth Admin API or Dashboard (see below). |
| **Production** | **Do NOT import `users.csv`.** Create every `public.users` row via a Supabase Auth signup webhook/trigger or verified backend onboarding flow using the real `auth.users.id`. |

---

## 3. Safe Development-Only Account Seeding Procedure

To test real login flows in **development only** (never run against production):

1. Create a small set of test accounts (e.g., 1 `admin`, 1 `dispatcher`, 1 `doctor` for `H001`, 1 `paramedic`) using the **Supabase Dashboard → Authentication → Users → Add User** or the server-side Supabase Auth Admin API (`supabase.auth.admin.create_user(...)` using a server-only service role key kept strictly in backend `.env` — never committed or exposed to frontend).
2. Capture each newly created real `auth.users.id` UUID.
3. Update **only** those matching development rows in `public.users` (or insert new rows for them) so `auth_user_id` equals the real Supabase Auth UUID:
   ```sql
   -- Example for a single dev account AFTER creating it via Supabase Auth UI/Admin API:
   UPDATE public.users
   SET auth_user_id = '<REAL_SUPABASE_AUTH_USER_UUID>'
   WHERE email = 'dispatcher.01@mediflow-demo.local';
   ```
4. Once Auth middleware is implemented, enforce standard **Row Level Security (RLS)** on `public.*` tables if any frontend client queries Supabase directly.

---

## 4. Safe Security Guardrails

- Never add `password` / `password_hash` columns to `public.users`.
- Never write synthetic rows directly into `auth.users`.
- Never bypass JWT verification in FastAPI for `@mediflow-demo.local` emails.
- Never commit `SUPABASE_SERVICE_ROLE_KEY` or real test passwords to Git.
