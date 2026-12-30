"""Read-only Supabase PostgreSQL connection & Alembic state checker for MEDORA.

Safety guarantees:
  - Read-only: runs only SELECT 1, alembic_version lookup, and table listing.
  - Never prints passwords, query strings, or secret values (uses URL masking).
  - Never creates/modifies/drops tables or executes migrations.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
CERT_PATH = BACKEND_DIR / "certificates" / "prod-ca-2021.crt"


def _mask_db_url(raw_url: str) -> str:
    try:
        from sqlalchemy.engine import make_url

        return make_url(raw_url).render_as_string(hide_password=True)
    except Exception:
        return "<invalid-or-unparseable-url>"


def main() -> int:
    print("=== MEDORA SUPABASE POSTGRESQL READ-ONLY CHECK ===")
    print(f"Backend dir: {BACKEND_DIR}")
    print(f"SSL CA cert exists ({CERT_PATH.name}): {CERT_PATH.is_file()}")

    try:
        import pg8000  # noqa: F401

        print("Driver pg8000: INSTALLED")
    except ImportError:
        print("Driver pg8000: MISSING (install via: pip install -r backend/requirements.txt)")

    env_path = BACKEND_DIR / ".env"
    print(f"backend/.env exists: {env_path.is_file()}")

    # Resolve DATABASE_URL without printing secret values.
    db_url = os.environ.get("DATABASE_URL")
    if not db_url and env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("DATABASE_URL=") and not stripped.startswith("#"):
                db_url = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                break

    if not db_url:
        print("DATABASE_URL: NOT CONFIGURED")
        print(
            "Action required: Copy backend/.env.example to backend/.env and set your "
            "real Supabase PostgreSQL DATABASE_URL (postgresql+pg8000://...)."
        )
        return 2

    print(f"DATABASE_URL (masked): {_mask_db_url(db_url)}")
    if not db_url.startswith("postgresql+pg8000://"):
        print(
            "WARNING: backend/app/database/session.py uses pg8000 ssl_context connect_args. "
            "Ensure DATABASE_URL starts with 'postgresql+pg8000://'."
        )

    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    try:
        from sqlalchemy import inspect, text
        from app.database.session import engine


        with engine.connect() as conn:

            val = conn.execute(text("SELECT 1")).scalar_one()
            print(f"Connection SUCCESSFUL: SELECT 1 returned {val}")
            inspector = inspect(conn)
            tables = sorted(inspector.get_table_names(schema="public"))
            print(f"Public tables ({len(tables)}): {tables}")
            if "alembic_version" in tables:
                ver = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
                print(f"Current alembic_version: {[r[0] for r in ver]}")
            else:
                print("Current alembic_version: NOT INITIALIZED (migrations have not been applied)")
        return 0
    except Exception as exc:

        print(f"Connection FAILED: {type(exc).__name__}. Check local configuration.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
