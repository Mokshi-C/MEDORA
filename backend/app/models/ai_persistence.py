from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class AIExecution(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable record of an AI Engine multi-agent execution and approval outcome."""

    __tablename__ = "ai_executions"
    __table_args__ = (
        CheckConstraint(
            "approval_status IN ('pending', 'approved', 'rejected', 'escalated_external', 'cancelled')",
            name="approval_status_valid",
        ),
        Index("ix_ai_executions_emergency_code_created", "emergency_code", "created_at"),
        Index("ix_ai_executions_approval_status_created", "approval_status", "created_at"),
    )

    execution_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    workflow_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    optimization_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    previous_execution_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)

    emergency_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    emergency_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("emergencies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    status: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    approval_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
        index=True,
    )
    demand_model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recommended_hospital_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assigned_hospital_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    solver_status: Mapped[str | None] = mapped_column(String(64), nullable=True)

    excluded_hospital_codes: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    agent_statuses: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    agents_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    transitions: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    timeline: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    decision_history: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    result_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    requires_human_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    automatic_dispatch_performed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_synthetic_data: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)


class AIHospitalForecast(UUIDPrimaryKeyMixin, Base):
    """Advisory ML forecast snapshot per hospital/model (never used as confirmed capacity)."""

    __tablename__ = "ai_hospital_forecasts"
    __table_args__ = (
        CheckConstraint("prediction_raw >= 0", name="prediction_non_negative"),
        CheckConstraint("forecast_horizon_hours > 0", name="horizon_positive"),
        Index(
            "ix_ai_forecasts_hospital_model_asof",
            "hospital_code",
            "model_name",
            "model_version",
            "as_of_timestamp_utc",
        ),
    )

    hospital_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    hospital_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    forecast_horizon_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )

    as_of_timestamp_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    target_start_timestamp_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    target_end_timestamp_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    predicted_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    feature_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    prediction_raw: Mapped[float] = mapped_column(Float, nullable=False)
    prediction_rounded: Mapped[int] = mapped_column(Integer, nullable=False)
    operational_capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    validation_status: Mapped[str] = mapped_column(String(64), nullable=False)

    is_stale: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_synthetic_data: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    inputs_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


class ReplanningEventRecord(UUIDPrimaryKeyMixin, Base):
    """Audit history of dynamic replanning events and linked re-optimized workflows."""

    __tablename__ = "replanning_events"
    __table_args__ = (
        CheckConstraint("replan_version >= 1", name="replan_version_positive"),
        Index("ix_replanning_events_emergency_occurred", "emergency_code", "occurred_at_utc"),
    )

    event_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    previous_execution_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    new_execution_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    previous_workflow_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    new_workflow_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    emergency_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    emergency_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("emergencies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    trigger_type: Mapped[str] = mapped_column(String(64), nullable=False)
    excluded_hospital_codes: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    previous_hospital_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_hospital_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    replan_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default=text("2")
    )
    replanning_status: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    solver_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    change_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    requires_human_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    automatic_dispatch_performed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    occurred_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
