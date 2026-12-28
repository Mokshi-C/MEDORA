from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import Field

from app.models.enums import AmbulanceStatus, AmbulanceType
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class AmbulanceCreate(StrictRequestModel):
    vehicle_number: str = Field(min_length=1, max_length=50)
    call_sign: str | None = Field(default=None, max_length=50)
    home_hospital_id: UUID | None = None
    assigned_paramedic_id: UUID | None = None
    ambulance_type: AmbulanceType = AmbulanceType.BASIC
    status: AmbulanceStatus = AmbulanceStatus.AVAILABLE
    has_ventilator: bool = False
    has_oxygen: bool = True
    has_defibrillator: bool = True
    current_latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    current_longitude: Decimal | None = Field(default=None, ge=-180, le=180)
    audit: AuditActorContext | None = None


class AmbulanceStatusUpdate(StrictRequestModel):
    status: AmbulanceStatus
    audit: AuditActorContext | None = None


class AmbulanceLocationUpdate(StrictRequestModel):
    current_latitude: Decimal = Field(ge=-90, le=90)
    current_longitude: Decimal = Field(ge=-180, le=180)
    last_location_at: datetime | None = None
    audit: AuditActorContext | None = None


class AmbulanceResponse(ORMBaseModel):
    id: UUID
    vehicle_number: str
    call_sign: str | None
    home_hospital_id: UUID | None
    assigned_paramedic_id: UUID | None
    ambulance_type: AmbulanceType
    status: AmbulanceStatus
    has_ventilator: bool
    has_oxygen: bool
    has_defibrillator: bool
    current_latitude: Decimal | None
    current_longitude: Decimal | None
    last_location_at: datetime | None
    created_at: datetime
    updated_at: datetime
