from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.dependencies.db import get_db
from app.schemas.patient import PatientCreate, PatientResponse, PatientUpdate
from app.services import patient_service

router = APIRouter(prefix="/patients", tags=["Patients"])


@router.post(
    "",
    response_model=PatientResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a patient",
)
def register_patient(
    payload: PatientCreate,
    db: Session = Depends(get_db),
) -> PatientResponse:
    return patient_service.create_patient(db, payload)


@router.get(
    "/{patient_id}",
    response_model=PatientResponse,
    summary="Get patient by ID",
)
def get_patient(
    patient_id: UUID,
    db: Session = Depends(get_db),
) -> PatientResponse:
    return patient_service.get_patient(db, patient_id)


@router.patch(
    "/{patient_id}",
    response_model=PatientResponse,
    summary="Update patient details",
)
def update_patient(
    patient_id: UUID,
    payload: PatientUpdate,
    db: Session = Depends(get_db),
) -> PatientResponse:
    return patient_service.update_patient(db, patient_id, payload)
