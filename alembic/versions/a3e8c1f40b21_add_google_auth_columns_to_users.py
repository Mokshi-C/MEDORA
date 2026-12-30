"""add_auth_columns_to_users

Revision ID: a3e8c1f40b21
Revises: 9d4f7c2b1e08
Create Date: 2026-12-30 16:50:00.000000

Purely additive migration adding local Argon2id & Google Identity Services columns
to public.users:
  - password_hash  (VARCHAR(255), NULL — nullable for Google-only accounts)
  - google_sub     (VARCHAR(128), NULL, UNIQUE)
  - avatar_url     (VARCHAR(512), NULL)
  - auth_provider  (VARCHAR(32), NOT NULL, DEFAULT 'supabase')
  - last_login_at  (TIMESTAMPTZ, NULL)

Verified read-only pre-flight on Supabase PostgreSQL:
  - Current revision: 9d4f7c2b1e08
  - Existing public.users rows: 280
  - Duplicate lower(email): 0
  - Duplicate auth_user_id: 0

Preserves all 280 existing public.users rows, roles, relationships, and indexes.
DO NOT RUN against Supabase without explicit approval.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "a3e8c1f40b21"
down_revision: Union[str, Sequence[str], None] = "9d4f7c2b1e08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable/default local-auth and Google-auth columns to users."""
    op.add_column("users", sa.Column("password_hash", sa.String(length=255), nullable=True))
    op.add_column("users", sa.Column("google_sub", sa.String(length=128), nullable=True))
    op.add_column("users", sa.Column("avatar_url", sa.String(length=512), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "auth_provider",
            sa.String(length=32),
            server_default=sa.text("'supabase'"),
            nullable=False,
        ),
    )
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint(op.f("uq_users_google_sub"), "users", ["google_sub"])
    op.create_index(op.f("ix_users_auth_provider"), "users", ["auth_provider"], unique=False)


def downgrade() -> None:
    """Remove additive local-auth and Google-auth columns from users."""
    op.drop_index(op.f("ix_users_auth_provider"), table_name="users")
    op.drop_constraint(op.f("uq_users_google_sub"), "users", type_="unique")
    op.drop_column("users", "last_login_at")
    op.drop_column("users", "auth_provider")
    op.drop_column("users", "avatar_url")
    op.drop_column("users", "google_sub")
    op.drop_column("users", "password_hash")
