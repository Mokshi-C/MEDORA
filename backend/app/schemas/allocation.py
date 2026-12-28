from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.models.enums import AllocationStatus, HospitalResponseDecision
from app.schemas.common import AuditActorContext, ORMBaseModel, StrictRequestModel


class AllocationCreate(StrictRequestModel):
    """Create an allocation; optionally reserves resource inventory atomically."""

    emergency_id: UUID
    hospital_id: UUID
    resource_id: UUID | None = None
    ambulance_id: UUID | None = None
    created_by_user_id: UUID | None = None
    quantity_allocated: int = Field(default=1, gt=0)
    reserve_resource: bool = True
    expected_resource_version: int | None = Field(default=None, ge=1)
    priority_score: Decimal | None = Field(default=None, ge=0, le=999.999)
    distance_km: Decimal | None = Field(default=None, ge=0)
    estimated_eta_minutes: int | None = Field(default=None, ge=0)
    rationale: str | None = None
    reservation_expires_at: datetime | None = None
    audit: AuditActorContext | None = None


class AllocationDecisionRequest(StrictRequestModel):
    """Hospital acceptance, conditional acceptance, or rejection of an allocation."""

    decision: Literal[
        HospitalResponseDecision.ACCEPTED,
        HospitalResponseDecision.REJECTED,
        HospitalResponseDecision.CONDITIONAL,
    ]
    responded_by_user_id: UUID | None = None
    reason: str | None = None
    conditions: str | None = None
    confirmed_eta_minutes: int | None = Field(default=None, ge=0)
    audit: AuditActorContext | None = None


class HospitalDecisionRecordResponse(ORMBaseModel):
    id: UUID
    allocation_id: UUID
    hospital_id: UUID
    responded_by_user_id: UUID | None
    decision: HospitalResponseDecision
    reason: str | None
    conditions: str | None
    confirmed_eta_minutes: int | None
    responded_at: datetime
    created_at: datetime
    updated_at: datetime


class AllocationResponse(ORMBaseModel):
    id: UUID
    emergency_id: UUID
    hospital_id: UUID
    resource_id: UUID | None
    ambulance_id: UUID | None
    created_by_user_id: UUID | None
    quantity_allocated: int
    status: AllocationStatus
    priority_score: Decimal | None
    distance_km: Decimal | None
    estimated_eta_minutes: int | None
    rationale: str | None
    revalidation_version: int | None
    revalidated_at: datetime | None
    reservation_expires_at: datetime | None
    allocated_at: datetime
    confirmed_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AllocationDecisionResult(ORMBaseModel):
    allocation: AllocationResponse
    hospital_response: HospitalDecisionRecordResponse
