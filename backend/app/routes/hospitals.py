from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.models.enums import HospitalOperationalStatus
from app.schemas.common import PaginatedResponse
from app.schemas.hospital import (
    HospitalCreate,
    HospitalOperationalStatusUpdate,
    HospitalResponseSchema,
    HospitalUpdate,
)
from app.services import hospital_service

router = APIRouter(prefix="/hospitals", tags=["Hospitals"])


@router.post(
    "",
    response_model=HospitalResponseSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Register a hospital",
)
def register_hospital(
    payload: HospitalCreate,
    db: Session = Depends(get_db),
) -> HospitalResponseSchema:
    return hospital_service.create_hospital(db, payload)


@router.get(
    "",
    response_model=PaginatedResponse[HospitalResponseSchema],
    summary="List hospitals",
)
def list_hospitals(
    city: str | None = Query(default=None, max_length=100),
    operational_status: HospitalOperationalStatus | None = Query(default=None),
    is_accepting_emergencies: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[HospitalResponseSchema]:
    items, total = hospital_service.list_hospitals(
        db,
        city=city,
        operational_status=operational_status,
        is_accepting_emergencies=is_accepting_emergencies,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{hospital_id}",
    response_model=HospitalResponseSchema,
    summary="Get hospital by ID",
)
def get_hospital(
    hospital_id: UUID,
    db: Session = Depends(get_db),
) -> HospitalResponseSchema:
    return hospital_service.get_hospital(db, hospital_id)


@router.patch(
    "/{hospital_id}",
    response_model=HospitalResponseSchema,
    summary="Update hospital details",
)
def update_hospital(
    hospital_id: UUID,
    payload: HospitalUpdate,
    db: Session = Depends(get_db),
) -> HospitalResponseSchema:
    return hospital_service.update_hospital(db, hospital_id, payload)


@router.patch(
    "/{hospital_id}/status",
    response_model=HospitalResponseSchema,
    summary="Update hospital operational status",
)
def update_hospital_status(
    hospital_id: UUID,
    payload: HospitalOperationalStatusUpdate,
    db: Session = Depends(get_db),
) -> HospitalResponseSchema:
    return hospital_service.update_hospital_status(db, hospital_id, payload)
