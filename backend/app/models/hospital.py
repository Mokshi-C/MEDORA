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
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import HospitalOperationalStatus, ResourceType
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.allocation import Allocation, HospitalResponse
    from app.models.ambulance import Ambulance
    from app.models.hospital_staff import HospitalStaff
    from app.models.user import User


class Hospital(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "hospitals"
    __table_args__ = (
        CheckConstraint("latitude >= -90 AND latitude <= 90", name="latitude_range"),
        CheckConstraint("longitude >= -180 AND longitude <= 180", name="longitude_range"),
        CheckConstraint(
            "trauma_level IS NULL OR (trauma_level >= 1 AND trauma_level <= 5)",
            name="trauma_level_range",
        ),
        Index(
            "ix_hospitals_status_accepting_city",
            "operational_status",
            "is_accepting_emergencies",
            "city",
        ),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    state: Mapped[str] = mapped_column(String(100), nullable=False)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)

    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)

    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    emergency_hotline: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)

    hospital_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    trauma_level: Mapped[int | None] = mapped_column(Integer, nullable=True)

    operational_status: Mapped[HospitalOperationalStatus] = mapped_column(
        Enum(
            HospitalOperationalStatus,
            name="operational_status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=HospitalOperationalStatus.ACTIVE,
        server_default=text("'active'"),
        index=True,
    )
    is_accepting_emergencies: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
        index=True,
    )
    specialties: Mapped[list[str] | dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    resources: Mapped[list[HospitalResource]] = relationship(
        back_populates="hospital",
        cascade="all, delete-orphan",
    )
    staff_users: Mapped[list[User]] = relationship(back_populates="hospital")
    staff_members: Mapped[list[HospitalStaff]] = relationship(
        back_populates="hospital",
        cascade="all, delete-orphan",
    )
    ambulances: Mapped[list[Ambulance]] = relationship(back_populates="home_hospital")
    allocations: Mapped[list[Allocation]] = relationship(back_populates="hospital")
    responses: Mapped[list[HospitalResponse]] = relationship(back_populates="hospital")


class HospitalResource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "hospital_resources"
    __table_args__ = (
        UniqueConstraint(
            "hospital_id",
            "resource_type",
            name="uq_hospital_resources_hospital_resource_type",
        ),
        CheckConstraint("total_quantity >= 0", name="total_non_negative"),
        CheckConstraint("available_quantity >= 0", name="available_non_negative"),
        CheckConstraint("reserved_quantity >= 0", name="reserved_non_negative"),
        CheckConstraint(
            "available_quantity + reserved_quantity <= total_quantity",
            name="balance_within_total",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "ix_hospital_resources_type_available",
            "resource_type",
            "available_quantity",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    resource_type: Mapped[ResourceType] = mapped_column(
        Enum(
            ResourceType,
            name="resource_type",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    total_quantity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    available_quantity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    reserved_quantity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    # Optimistic locking / transactional revalidation version token.
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    hospital: Mapped[Hospital] = relationship(back_populates="resources")
    allocations: Mapped[list[Allocation]] = relationship(back_populates="resource")

    __mapper_args__ = {"version_id_col": version}
