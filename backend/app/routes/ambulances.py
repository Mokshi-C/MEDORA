from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.models.enums import AmbulanceStatus
from app.schemas.ambulance import (
    AmbulanceCreate,
    AmbulanceLocationUpdate,
    AmbulanceResponse,
    AmbulanceStatusUpdate,
)
from app.schemas.common import PaginatedResponse
from app.services import ambulance_service

router = APIRouter(prefix="/ambulances", tags=["Ambulances"])


@router.post(
    "",
    response_model=AmbulanceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an ambulance",
)
def register_ambulance(
    payload: AmbulanceCreate,
    db: Session = Depends(get_db),
) -> AmbulanceResponse:
    return ambulance_service.create_ambulance(db, payload)


@router.get(
    "",
    response_model=PaginatedResponse[AmbulanceResponse],
    summary="List ambulances",
)
def list_ambulances(
    ambulance_status: AmbulanceStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AmbulanceResponse]:
    items, total = ambulance_service.list_ambulances(
        db,
        status=ambulance_status,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{ambulance_id}",
    response_model=AmbulanceResponse,
    summary="Get ambulance by ID",
)
def get_ambulance(
    ambulance_id: UUID,
    db: Session = Depends(get_db),
) -> AmbulanceResponse:
    return ambulance_service.get_ambulance(db, ambulance_id)


@router.patch(
    "/{ambulance_id}/status",
    response_model=AmbulanceResponse,
    summary="Update ambulance status",
)
def update_ambulance_status(
    ambulance_id: UUID,
    payload: AmbulanceStatusUpdate,
    db: Session = Depends(get_db),
) -> AmbulanceResponse:
    return ambulance_service.update_ambulance_status(db, ambulance_id, payload)


@router.patch(
    "/{ambulance_id}/location",
    response_model=AmbulanceResponse,
    summary="Update ambulance GPS location",
)
def update_ambulance_location(
    ambulance_id: UUID,
    payload: AmbulanceLocationUpdate,
    db: Session = Depends(get_db),
) -> AmbulanceResponse:
    return ambulance_service.update_ambulance_location(db, ambulance_id, payload)
