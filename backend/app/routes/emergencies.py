from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.models.enums import EmergencySeverity, EmergencyStatus
from app.schemas.common import PaginatedResponse
from app.schemas.emergency import (
    EmergencyCreate,
    EmergencyResponse,
    EmergencyStatusUpdate,
)
from app.services import emergency_service

router = APIRouter(prefix="/emergencies", tags=["Emergencies"])


@router.post(
    "",
    response_model=EmergencyResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an emergency case",
)
def create_emergency(
    payload: EmergencyCreate,
    db: Session = Depends(get_db),
) -> EmergencyResponse:
    return emergency_service.create_emergency(db, payload)


@router.get(
    "",
    response_model=PaginatedResponse[EmergencyResponse],
    summary="List emergencies with optional severity and status filters",
)
def list_emergencies(
    severity: EmergencySeverity | None = Query(default=None),
    emergency_status: EmergencyStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EmergencyResponse]:
    items, total = emergency_service.list_emergencies(
        db,
        severity=severity,
        status=emergency_status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{emergency_id}",
    response_model=EmergencyResponse,
    summary="Get emergency case by ID",
)
def get_emergency(
    emergency_id: UUID,
    db: Session = Depends(get_db),
) -> EmergencyResponse:
    return emergency_service.get_emergency(db, emergency_id)


@router.patch(
    "/{emergency_id}/status",
    response_model=EmergencyResponse,
    summary="Update emergency status",
)
def update_emergency_status(
    emergency_id: UUID,
    payload: EmergencyStatusUpdate,
    db: Session = Depends(get_db),
) -> EmergencyResponse:
    return emergency_service.update_emergency_status(db, emergency_id, payload)
