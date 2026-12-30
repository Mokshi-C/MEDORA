from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field, model_validator

from app.models.enums import ResourceType
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class HospitalResourceUpdate(StrictRequestModel):
    """Create or update authoritative inventory counts for a hospital resource type."""

    total_quantity: int = Field(ge=0)
    available_quantity: int = Field(ge=0)
    reserved_quantity: int = Field(default=0, ge=0)
    expected_version: int | None = Field(default=None, ge=1)
    notes: str | None = None
    audit: AuditActorContext | None = None

    @model_validator(mode="after")
    def validate_balance(self) -> HospitalResourceUpdate:
        if self.available_quantity + self.reserved_quantity > self.total_quantity:
            raise ValueError(
                "available_quantity + reserved_quantity cannot exceed total_quantity"
            )
        return self


class ResourceReservationRequest(StrictRequestModel):
    """Safely reserve quantity using row-level lock and optional optimistic version check."""

    quantity: int = Field(gt=0)
    expected_version: int | None = Field(default=None, ge=1)
    emergency_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=500)
    audit: AuditActorContext | None = None


class ResourceReleaseRequest(StrictRequestModel):
    """Release previously reserved quantity back to available inventory."""

    quantity: int = Field(gt=0)
    expected_version: int | None = Field(default=None, ge=1)
    emergency_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=500)
    audit: AuditActorContext | None = None


class HospitalResourceResponse(ORMBaseModel):
    id: UUID
    hospital_id: UUID
    resource_type: ResourceType
    total_quantity: int
    available_quantity: int
    reserved_quantity: int
    version: int
    notes: str | None
    last_verified_at: datetime | None
    created_at: datetime
    updated_at: datetime
