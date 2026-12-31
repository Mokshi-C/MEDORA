from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import UserRole
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.allocation import Allocation, HospitalResponse
    from app.models.ambulance import Ambulance
    from app.models.audit_log import AuditLog
    from app.models.emergency import Emergency
    from app.models.hospital import Hospital
    from app.models.hospital_staff import HospitalStaff


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Application user profile linked to Supabase Auth (no passwords stored)."""

    __tablename__ = "users"

    auth_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        unique=True,
        index=True,
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)

    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            name="role",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    hospital_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    password_hash: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    google_sub: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        unique=True,
    )
    avatar_url: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    auth_provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="supabase",
        server_default=text("'supabase'"),
        index=True,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    hospital: Mapped[Hospital | None] = relationship(back_populates="staff_users")
    staff_profile: Mapped[HospitalStaff | None] = relationship(
        back_populates="user",
        uselist=False,
    )
    reported_emergencies: Mapped[list[Emergency]] = relationship(
        back_populates="reported_by_user",
        foreign_keys="Emergency.reported_by_user_id",
    )
    assigned_ambulances: Mapped[list[Ambulance]] = relationship(
        back_populates="assigned_paramedic",
        foreign_keys="Ambulance.assigned_paramedic_id",
    )
    created_allocations: Mapped[list[Allocation]] = relationship(
        back_populates="created_by_user",
        foreign_keys="Allocation.created_by_user_id",
    )
    hospital_responses: Mapped[list[HospitalResponse]] = relationship(
        back_populates="responded_by_user",
        foreign_keys="HospitalResponse.responded_by_user_id",
    )
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="actor_user")
