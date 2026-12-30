"""DEVELOPMENT-ONLY RBAC test account seeder for MEDORA.

SAFETY GUARD:
  - Strictly REFUSES to run when MEDORA_ENV=production or when target DATABASE_URL
    points to Supabase (pooler.supabase.com / *.supabase.co / kmngxhhkpjkojbraymeg).
  - Seeds all 6 RBAC role accounts into an isolated local SQLite file ONLY:
    ai_engine_api_state/dev_rbac_users.db
  - Generates ephemeral random passwords per run (never hardcoded, never stored plaintext;
    hashed with Argon2id via ai_engine_api.security.hash_password).
  - NEVER creates fake users in production Supabase PostgreSQL!
"""
from __future__ import annotations

import os
import secrets
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_engine_api.security import hash_password

DEV_DB_PATH = ROOT / "ai_engine_api_state" / "dev_rbac_users.db"

DEV_ACCOUNTS = [
    ("dev.admin@medora-dev.local", "Dev Admin", "admin", None),
    ("dev.dispatcher@medora-dev.local", "Dev Dispatcher", "dispatcher", None),
    ("dev.staff.h001@medora-dev.local", "Dev Hospital Staff (H001)", "hospital_staff", "H001"),
    ("dev.doctor.h001@medora-dev.local", "Dev Doctor (H001)", "doctor", "H001"),
    ("dev.paramedic.h001@medora-dev.local", "Dev Paramedic (H001)", "paramedic", "H001"),
    ("dev.viewer@medora-dev.local", "Dev Read-Only Viewer", "viewer", None),
]


def _assert_not_production() -> None:
    env_name = os.environ.get("MEDORA_ENV", "development").strip().lower()
    if env_name in ("prod", "production", "staging"):
        raise RuntimeError("REFUSED: Cannot seed dev RBAC accounts when MEDORA_ENV is production/staging.")
    db_url = os.environ.get("DATABASE_URL", "").lower()
    if any(tok in db_url for tok in ("supabase.com", "supabase.co", "kmngxhhkpjkojbraymeg")):
        raise RuntimeError("REFUSED: DATABASE_URL targets Supabase production; dev seeder only writes local SQLite.")


def main() -> int:
    _assert_not_production()
    DEV_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()

    with sqlite3.connect(str(DEV_DB_PATH)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dev_users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin','dispatcher','hospital_staff','doctor','paramedic','viewer')),
                hospital_code TEXT,
                password_hash TEXT NOT NULL,
                auth_provider TEXT NOT NULL DEFAULT 'local',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        for email, full_name, role, hospital_code in DEV_ACCOUNTS:
            ephemeral_pw = secrets.token_urlsafe(14) + "A1"
            pw_hash = hash_password(ephemeral_pw)
            conn.execute(
                """
                INSERT INTO dev_users (id, email, full_name, role, hospital_code, password_hash, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(email) DO UPDATE SET role=excluded.role, hospital_code=excluded.hospital_code, updated_at=excluded.updated_at
                """,
                (str(uuid.uuid4()), email, full_name, role, hospital_code, pw_hash, now_iso, now_iso),
            )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM dev_users").fetchone()[0]
        rows = conn.execute("SELECT email, role, hospital_code, is_active FROM dev_users ORDER BY role").fetchall()

    print(f"Seeded {count} Argon2id-hashed dev RBAC accounts into ISOLATED SQLite: {DEV_DB_PATH}")
    print("(Production Supabase PostgreSQL was NOT touched; no passwords printed or stored in plaintext.)")
    for email, role, hcode, active in rows:
        print(f"  - {email} | role={role} | hospital={hcode or 'ALL'} | active={bool(active)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
