from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import Field

from app.models.enums import HospitalOperationalStatus
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class HospitalCreate(StrictRequestModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=50)
    address: str = Field(min_length=1)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=100)
    postal_code: str | None = Field(default=None, max_length=20)
    latitude: Decimal = Field(ge=-90, le=90)
    longitude: Decimal = Field(ge=-180, le=180)
    phone: str | None = Field(default=None, max_length=30)
    emergency_hotline: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=255)
    hospital_type: str | None = Field(default=None, max_length=50)
    trauma_level: int | None = Field(default=None, ge=1, le=5)
    operational_status: HospitalOperationalStatus = HospitalOperationalStatus.ACTIVE
    is_accepting_emergencies: bool = True
    specialties: list[str] | dict[str, Any] | None = None
    audit: AuditActorContext | None = None


class HospitalUpdate(StrictRequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = Field(default=None, min_length=1)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    state: str | None = Field(default=None, min_length=1, max_length=100)
    postal_code: str | None = Field(default=None, max_length=20)
    latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    longitude: Decimal | None = Field(default=None, ge=-180, le=180)
    phone: str | None = Field(default=None, max_length=30)
    emergency_hotline: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=255)
    hospital_type: str | None = Field(default=None, max_length=50)
    trauma_level: int | None = Field(default=None, ge=1, le=5)
    is_accepting_emergencies: bool | None = None
    specialties: list[str] | dict[str, Any] | None = None
    audit: AuditActorContext | None = None


class HospitalOperationalStatusUpdate(StrictRequestModel):
    operational_status: HospitalOperationalStatus
    is_accepting_emergencies: bool | None = None
    audit: AuditActorContext | None = None


class HospitalResponseSchema(ORMBaseModel):
    id: UUID
    name: str
    code: str
    address: str
    city: str
    state: str
    postal_code: str | None
    latitude: Decimal
    longitude: Decimal
    phone: str | None
    emergency_hotline: str | None
    email: str | None
    hospital_type: str | None
    trauma_level: int | None
    operational_status: HospitalOperationalStatus
    is_accepting_emergencies: bool
    specialties: list[str] | dict[str, Any] | None
    created_at: datetime
    updated_at: datetime
