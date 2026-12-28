from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import AmbulanceStatus, AmbulanceType
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.allocation import Allocation
    from app.models.hospital import Hospital
    from app.models.user import User


class Ambulance(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "ambulances"
    __table_args__ = (
        CheckConstraint(
            "current_latitude IS NULL OR (current_latitude >= -90 AND current_latitude <= 90)",
            name="current_latitude_range",
        ),
        CheckConstraint(
            "current_longitude IS NULL OR (current_longitude >= -180 AND current_longitude <= 180)",
            name="current_longitude_range",
        ),
    )

    vehicle_number: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    call_sign: Mapped[str | None] = mapped_column(String(50), nullable=True, unique=True)

    home_hospital_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    assigned_paramedic_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    ambulance_type: Mapped[AmbulanceType] = mapped_column(
        Enum(
            AmbulanceType,
            name="ambulance_type",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=AmbulanceType.BASIC,
        server_default=text("'basic'"),
    )
    status: Mapped[AmbulanceStatus] = mapped_column(
        Enum(
            AmbulanceStatus,
            name="status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=AmbulanceStatus.AVAILABLE,
        server_default=text("'available'"),
        index=True,
    )

    has_ventilator: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    has_oxygen: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    has_defibrillator: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    current_latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    current_longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    last_location_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    home_hospital: Mapped[Hospital | None] = relationship(back_populates="ambulances")
    assigned_paramedic: Mapped[User | None] = relationship(
        back_populates="assigned_ambulances",
        foreign_keys=[assigned_paramedic_id],
    )
    allocations: Mapped[list[Allocation]] = relationship(back_populates="ambulance")
