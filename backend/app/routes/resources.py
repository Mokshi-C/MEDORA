from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.models.enums import ResourceType
from app.schemas.resource import (
    HospitalResourceResponse,
    HospitalResourceUpdate,
    ResourceReleaseRequest,
    ResourceReservationRequest,
)
from app.services import resource_service

router = APIRouter(prefix="/resources", tags=["Resources"])


@router.get(
    "/hospitals/{hospital_id}",
    response_model=list[HospitalResourceResponse],
    summary="Retrieve all resources for a hospital",
)
def get_hospital_resources(
    hospital_id: UUID,
    db: Session = Depends(get_db),
) -> list[HospitalResourceResponse]:
    return resource_service.list_hospital_resources(db, hospital_id)


@router.put(
    "/hospitals/{hospital_id}/{resource_type}",
    response_model=HospitalResourceResponse,
    summary="Create or update hospital resource availability",
)
def update_hospital_resource(
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: HospitalResourceUpdate,
    db: Session = Depends(get_db),
) -> HospitalResourceResponse:
    return resource_service.upsert_hospital_resource(
        db,
        hospital_id,
        resource_type,
        payload,
    )


@router.post(
    "/hospitals/{hospital_id}/{resource_type}/reserve",
    response_model=HospitalResourceResponse,
    summary="Reserve resource quantity with row-level locking",
)
def reserve_hospital_resource(
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: ResourceReservationRequest,
    db: Session = Depends(get_db),
) -> HospitalResourceResponse:
    return resource_service.reserve_resource(
        db,
        hospital_id,
        resource_type,
        payload,
    )


@router.post(
    "/hospitals/{hospital_id}/{resource_type}/release",
    response_model=HospitalResourceResponse,
    summary="Release reserved resource quantity safely",
)
def release_hospital_resource(
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: ResourceReleaseRequest,
    db: Session = Depends(get_db),
) -> HospitalResourceResponse:
    return resource_service.release_resource(
        db,
        hospital_id,
        resource_type,
        payload,
    )
