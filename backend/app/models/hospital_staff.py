from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import ShiftType, StaffAvailabilityStatus, StaffRole
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.hospital import Hospital
    from app.models.user import User


class HospitalStaff(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Clinical staff roster & readiness model (separate from app auth accounts).

    Readiness semantics:
      - available     : immediate readiness (on duty)
      - on_duty_busy  : reduced readiness (on duty, currently occupied)
      - on_call       : conditional / weighted readiness (NOT on duty; do not
                        exclude via is_on_duty=True filters)
      - off_shift     : unavailable (not on duty)
    """

    __tablename__ = "hospital_staff"
    __table_args__ = (
        CheckConstraint(
            "(availability_status IN ('available', 'on_duty_busy') AND is_on_duty = true) "
            "OR (availability_status IN ('on_call', 'off_shift') AND is_on_duty = false)",
            name="duty_consistency",
        ),
        CheckConstraint(
            "(shift_start_at IS NULL AND shift_end_at IS NULL) "
            "OR (shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL AND shift_end_at > shift_start_at)",
            name="shift_window",
        ),
        # Leftmost prefix covers hospital_id lookups.
        Index(
            "ix_hospital_staff_hospital_role_avail",
            "hospital_id",
            "staff_role",
            "availability_status",
        ),
        # Leftmost prefix covers department_specialty lookups.
        Index(
            "ix_hospital_staff_dept_avail",
            "department_specialty",
            "availability_status",
        ),
        # Partial composite index for half-open shift window queries at emergency reported_at.
        Index(
            "ix_hospital_staff_shift_window",
            "hospital_id",
            "shift_start_at",
            "shift_end_at",
            postgresql_where=text(
                "shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL"
            ),
        ),
    )

    employee_code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    staff_role: Mapped[StaffRole] = mapped_column(
        Enum(
            StaffRole,
            name="staff_role",
            length=30,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    department_specialty: Mapped[str] = mapped_column(String(100), nullable=False)
    shift: Mapped[ShiftType] = mapped_column(
        Enum(
            ShiftType,
            name="shift",
            length=20,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
    )
    shift_start_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    shift_end_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    availability_status: Mapped[StaffAvailabilityStatus] = mapped_column(
        Enum(
            StaffAvailabilityStatus,
            name="availability_status",
            length=20,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    license_number: Mapped[str | None] = mapped_column(
        String(80), nullable=True, unique=True
    )
    is_on_duty: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    hospital: Mapped[Hospital] = relationship(back_populates="staff_members")
    user: Mapped[User | None] = relationship(back_populates="staff_profile")
