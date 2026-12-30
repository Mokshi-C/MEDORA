from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base
from app.models.enums import AllocationStatus, HospitalResponseDecision
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.ambulance import Ambulance
    from app.models.emergency import Emergency
    from app.models.hospital import Hospital, HospitalResource
    from app.models.user import User


class Allocation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "allocations"
    __table_args__ = (
        CheckConstraint("quantity_allocated > 0", name="quantity_positive"),
        CheckConstraint("distance_km IS NULL OR distance_km >= 0", name="distance_non_negative"),
        CheckConstraint(
            "estimated_eta_minutes IS NULL OR estimated_eta_minutes >= 0",
            name="eta_non_negative",
        ),
        CheckConstraint(
            "revalidation_version IS NULL OR revalidation_version >= 1",
            name="revalidation_version_positive",
        ),
        # Guarantees at most one active allocation per emergency at the database level.
        Index(
            "uq_allocations_active_per_emergency",
            "emergency_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'reserved', 'confirmed', 'en_route', 'arrived')"
            ),
        ),
        Index("ix_allocations_hospital_status", "hospital_id", "status"),
        Index("ix_allocations_reservation_expiry", "status", "reservation_expires_at"),
    )

    emergency_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("emergencies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    resource_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospital_resources.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    ambulance_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ambulances.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    quantity_allocated: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    status: Mapped[AllocationStatus] = mapped_column(
        Enum(
            AllocationStatus,
            name="status",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=AllocationStatus.PENDING,
        server_default=text("'pending'"),
        index=True,
    )

    priority_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    distance_km: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    estimated_eta_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Captures HospitalResource.version at the time of transactional revalidation.
    revalidation_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reservation_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    allocated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    emergency: Mapped[Emergency] = relationship(back_populates="allocations")
    hospital: Mapped[Hospital] = relationship(back_populates="allocations")
    resource: Mapped[HospitalResource | None] = relationship(back_populates="allocations")
    ambulance: Mapped[Ambulance | None] = relationship(back_populates="allocations")
    created_by_user: Mapped[User | None] = relationship(
        back_populates="created_allocations",
        foreign_keys=[created_by_user_id],
    )
    hospital_responses: Mapped[list[HospitalResponse]] = relationship(
        back_populates="allocation",
        cascade="all, delete-orphan",
    )


class HospitalResponse(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "hospital_responses"
    __table_args__ = (
        CheckConstraint(
            "confirmed_eta_minutes IS NULL OR confirmed_eta_minutes >= 0",
            name="confirmed_eta_non_negative",
        ),
        Index(
            "ix_hospital_responses_hospital_decision_responded",
            "hospital_id",
            "decision",
            "responded_at",
        ),
    )

    allocation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("allocations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    responded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    decision: Mapped[HospitalResponseDecision] = mapped_column(
        Enum(
            HospitalResponseDecision,
            name="decision",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        index=True,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    conditions: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed_eta_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    responded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    allocation: Mapped[Allocation] = relationship(back_populates="hospital_responses")
    hospital: Mapped[Hospital] = relationship(back_populates="responses")
    responded_by_user: Mapped[User | None] = relationship(
        back_populates="hospital_responses",
        foreign_keys=[responded_by_user_id],
    )
