from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.models.enums import AllocationStatus
from app.schemas.allocation import (
    AllocationCreate,
    AllocationDecisionRequest,
    AllocationDecisionResult,
    AllocationResponse,
)
from app.schemas.audit_log import AuditLogResponse
from app.schemas.common import PaginatedResponse
from app.services import allocation_service

router = APIRouter(prefix="/allocations", tags=["Allocations"])


@router.post(
    "",
    response_model=AllocationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an allocation with optional atomic resource reservation",
)
def create_allocation(
    payload: AllocationCreate,
    db: Session = Depends(get_db),
) -> AllocationResponse:
    return allocation_service.create_allocation(db, payload)


@router.get(
    "",
    response_model=PaginatedResponse[AllocationResponse],
    summary="List allocations",
)
def list_allocations(
    emergency_id: UUID | None = Query(default=None),
    hospital_id: UUID | None = Query(default=None),
    allocation_status: AllocationStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AllocationResponse]:
    items, total = allocation_service.list_allocations(
        db,
        emergency_id=emergency_id,
        hospital_id=hospital_id,
        status=allocation_status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{allocation_id}",
    response_model=AllocationResponse,
    summary="Get allocation by ID",
)
def get_allocation(
    allocation_id: UUID,
    db: Session = Depends(get_db),
) -> AllocationResponse:
    return allocation_service.get_allocation(db, allocation_id)


@router.post(
    "/{allocation_id}/decision",
    response_model=AllocationDecisionResult,
    summary="Accept, conditionally accept, or reject a hospital allocation",
)
def submit_hospital_decision(
    allocation_id: UUID,
    payload: AllocationDecisionRequest,
    db: Session = Depends(get_db),
) -> AllocationDecisionResult:
    allocation, response_record = allocation_service.record_hospital_decision(
        db,
        allocation_id,
        payload,
    )
    return AllocationDecisionResult(
        allocation=allocation,
        hospital_response=response_record,
    )


@router.get(
    "/{allocation_id}/audit-logs",
    response_model=PaginatedResponse[AuditLogResponse],
    summary="Retrieve audit trail for an allocation",
)
def get_allocation_audit_logs(
    allocation_id: UUID,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuditLogResponse]:
    items, total = allocation_service.list_allocation_audit_logs(
        db,
        allocation_id,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)
