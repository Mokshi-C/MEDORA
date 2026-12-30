from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.models.enums import PatientSex
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class PatientCreate(StrictRequestModel):
    external_reference: str | None = Field(default=None, max_length=100)
    full_name: str | None = Field(default=None, max_length=150)
    age: int | None = Field(default=None, ge=0, le=150)
    sex: PatientSex = PatientSex.UNKNOWN
    blood_type: str | None = Field(default=None, max_length=10)
    phone: str | None = Field(default=None, max_length=30)
    emergency_contact_name: str | None = Field(default=None, max_length=150)
    emergency_contact_phone: str | None = Field(default=None, max_length=30)
    allergies: str | None = None
    medical_conditions: str | None = None
    current_medications: str | None = None
    notes: str | None = None
    audit: AuditActorContext | None = None


class PatientUpdate(StrictRequestModel):
    full_name: str | None = Field(default=None, max_length=150)
    age: int | None = Field(default=None, ge=0, le=150)
    sex: PatientSex | None = None
    blood_type: str | None = Field(default=None, max_length=10)
    phone: str | None = Field(default=None, max_length=30)
    emergency_contact_name: str | None = Field(default=None, max_length=150)
    emergency_contact_phone: str | None = Field(default=None, max_length=30)
    allergies: str | None = None
    medical_conditions: str | None = None
    current_medications: str | None = None
    notes: str | None = None
    audit: AuditActorContext | None = None


class PatientResponse(ORMBaseModel):
    id: UUID
    external_reference: str | None
    full_name: str | None
    age: int | None
    sex: PatientSex
    blood_type: str | None
    phone: str | None
    emergency_contact_name: str | None
    emergency_contact_phone: str | None
    allergies: str | None
    medical_conditions: str | None
    current_medications: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
