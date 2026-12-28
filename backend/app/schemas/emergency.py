from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import Field

from app.models.enums import EmergencySeverity, EmergencyStatus
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class EmergencyCreate(StrictRequestModel):
    case_number: str = Field(min_length=1, max_length=50)
    patient_id: UUID | None = None
    reported_by_user_id: UUID | None = None
    emergency_type: str = Field(min_length=1, max_length=100)
    severity: EmergencySeverity
    status: EmergencyStatus = EmergencyStatus.REPORTED
    description: str | None = None
    pickup_address: str | None = None
    pickup_latitude: Decimal = Field(ge=-90, le=90)
    pickup_longitude: Decimal = Field(ge=-180, le=180)
    required_specialty: str | None = Field(default=None, max_length=100)
    required_resources: dict[str, Any] | None = None
    needs_icu: bool = False
    needs_ventilator: bool = False
    needs_oxygen: bool = False
    reported_at: datetime | None = None
    audit: AuditActorContext | None = None


class EmergencyStatusUpdate(StrictRequestModel):
    status: EmergencyStatus
    resolved_at: datetime | None = None
    audit: AuditActorContext | None = None


class EmergencyResponse(ORMBaseModel):
    id: UUID
    case_number: str
    patient_id: UUID | None
    reported_by_user_id: UUID | None
    emergency_type: str
    severity: EmergencySeverity
    status: EmergencyStatus
    description: str | None
    pickup_address: str | None
    pickup_latitude: Decimal
    pickup_longitude: Decimal
    required_specialty: str | None
    required_resources: dict[str, Any] | None
    needs_icu: bool
    needs_ventilator: bool
    needs_oxygen: bool
    reported_at: datetime
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime
