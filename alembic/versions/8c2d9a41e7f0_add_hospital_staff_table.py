"""add_hospital_staff_table

Revision ID: 8c2d9a41e7f0
Revises: 5f7f9376004a
Create Date: 2026-12-27 23:44:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "8c2d9a41e7f0"
down_revision: Union[str, Sequence[str], None] = "5f7f9376004a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create hospital_staff table with shift windows and non-redundant indexes."""
    op.create_table(
        "hospital_staff",
        sa.Column("employee_code", sa.String(length=50), nullable=False),
        sa.Column("hospital_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("full_name", sa.String(length=150), nullable=False),
        sa.Column(
            "staff_role",
            sa.Enum(
                "doctor",
                "nurse",
                "emergency_physician",
                "surgeon",
                "anaesthesiologist",
                "icu_specialist",
                "paramedic",
                name="staff_role",
                length=30,
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("department_specialty", sa.String(length=100), nullable=False),
        sa.Column(
            "shift",
            sa.Enum(
                "morning",
                "afternoon",
                "night",
                name="shift",
                length=20,
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("shift_start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("shift_end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "availability_status",
            sa.Enum(
                "available",
                "on_duty_busy",
                "on_call",
                "off_shift",
                name="availability_status",
                length=20,
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("license_number", sa.String(length=80), nullable=True),
        sa.Column(
            "is_on_duty",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(availability_status IN ('available', 'on_duty_busy') AND is_on_duty = true) "
            "OR (availability_status IN ('on_call', 'off_shift') AND is_on_duty = false)",
            name=op.f("ck_hospital_staff_duty_consistency"),
        ),
        sa.CheckConstraint(
            "(shift_start_at IS NULL AND shift_end_at IS NULL) "
            "OR (shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL AND shift_end_at > shift_start_at)",
            name=op.f("ck_hospital_staff_shift_window"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_hospital_staff_hospital_id_hospitals"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_hospital_staff_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hospital_staff")),
        sa.UniqueConstraint(
            "employee_code", name=op.f("uq_hospital_staff_employee_code")
        ),
        sa.UniqueConstraint(
            "license_number", name=op.f("uq_hospital_staff_license_number")
        ),
        sa.UniqueConstraint("user_id", name=op.f("uq_hospital_staff_user_id")),
    )
    op.create_index(
        op.f("ix_hospital_staff_availability_status"),
        "hospital_staff",
        ["availability_status"],
        unique=False,
    )
    op.create_index(
        "ix_hospital_staff_dept_avail",
        "hospital_staff",
        ["department_specialty", "availability_status"],
        unique=False,
    )
    op.create_index(
        "ix_hospital_staff_hospital_role_avail",
        "hospital_staff",
        ["hospital_id", "staff_role", "availability_status"],
        unique=False,
    )
    op.create_index(
        "ix_hospital_staff_shift_window",
        "hospital_staff",
        ["hospital_id", "shift_start_at", "shift_end_at"],
        unique=False,
        postgresql_where=sa.text(
            "shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL"
        ),
    )
    op.create_index(
        op.f("ix_hospital_staff_staff_role"),
        "hospital_staff",
        ["staff_role"],
        unique=False,
    )


def downgrade() -> None:
    """Drop hospital_staff table and its indexes."""
    op.drop_index(op.f("ix_hospital_staff_staff_role"), table_name="hospital_staff")
    op.drop_index(
        "ix_hospital_staff_shift_window",
        table_name="hospital_staff",
        postgresql_where=sa.text(
            "shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL"
        ),
    )
    op.drop_index("ix_hospital_staff_hospital_role_avail", table_name="hospital_staff")
    op.drop_index("ix_hospital_staff_dept_avail", table_name="hospital_staff")
    op.drop_index(
        op.f("ix_hospital_staff_availability_status"), table_name="hospital_staff"
    )
    op.drop_table("hospital_staff")
