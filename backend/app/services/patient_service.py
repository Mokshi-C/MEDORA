from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.dependencies.db import commit_or_rollback
from app.models.patient import Patient
from app.schemas.patient import PatientCreate, PatientUpdate
from app.services.audit_service import record_audit_event


def create_patient(db: Session, payload: PatientCreate) -> Patient:
    if payload.external_reference is not None:
        existing = db.scalar(
            select(Patient).where(
                Patient.external_reference == payload.external_reference
            )
        )
        if existing is not None:
            raise ConflictError(
                f"Patient with external_reference '{payload.external_reference}' already exists."
            )

    patient = Patient(**payload.model_dump(exclude={"audit"}))
    db.add(patient)
    db.flush()

    record_audit_event(
        db,
        action="patient.registered",
        entity_type="patient",
        entity_id=patient.id,
        new_state={
            "external_reference": patient.external_reference,
            "sex": patient.sex.value,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(patient)
    return patient


def get_patient(db: Session, patient_id: UUID) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None:
        raise NotFoundError(f"Patient '{patient_id}' not found.")
    return patient


def update_patient(
    db: Session, patient_id: UUID, payload: PatientUpdate
) -> Patient:
    patient = get_patient(db, patient_id)
    updates = payload.model_dump(exclude_unset=True, exclude={"audit"})

    for field, value in updates.items():
        setattr(patient, field, value)

    record_audit_event(
        db,
        action="patient.updated",
        entity_type="patient",
        entity_id=patient.id,
        new_state={"updated_fields": sorted(updates.keys())},
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(patient)
    return patient
