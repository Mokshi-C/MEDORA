from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import EmergencySeverity, EmergencyStatus
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.allocation import Allocation
    from app.models.audit_log import AuditLog
    from app.models.patient import Patient
    from app.models.user import User


class Emergency(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "emergencies"
    __table_args__ = (
        CheckConstraint(
            "pickup_latitude >= -90 AND pickup_latitude <= 90",
            name="pickup_latitude_range",
        ),
        CheckConstraint(
            "pickup_longitude >= -180 AND pickup_longitude <= 180",
            name="pickup_longitude_range",
        ),
        Index(
            "ix_emergencies_status_severity_reported",
            "status",
            "severity",
            "reported_at",
        ),
    )

    case_number: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("patients.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    reported_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    emergency_type: Mapped[str] = mapped_column(String(100), nullable=False)
    severity: Mapped[EmergencySeverity] = mapped_column(
        Enum(
            EmergencySeverity,
            name="severity",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    status: Mapped[EmergencyStatus] = mapped_column(
        Enum(
            EmergencyStatus,
            name="status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=EmergencyStatus.REPORTED,
        server_default=text("'reported'"),
        index=True,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    pickup_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    pickup_latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    pickup_longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)

    required_specialty: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    required_resources: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    needs_icu: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    needs_ventilator: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    needs_oxygen: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    patient: Mapped[Patient | None] = relationship(back_populates="emergencies")
    reported_by_user: Mapped[User | None] = relationship(
        back_populates="reported_emergencies",
        foreign_keys=[reported_by_user_id],
    )
    allocations: Mapped[list[Allocation]] = relationship(back_populates="emergency")
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="emergency")
