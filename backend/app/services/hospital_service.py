from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.dependencies.db import commit_or_rollback
from app.models.enums import HospitalOperationalStatus
from app.models.hospital import Hospital
from app.schemas.hospital import (
    HospitalCreate,
    HospitalOperationalStatusUpdate,
    HospitalUpdate,
)
from app.services.audit_service import record_audit_event


def create_hospital(db: Session, payload: HospitalCreate) -> Hospital:
    existing = db.scalar(select(Hospital).where(Hospital.code == payload.code))
    if existing is not None:
        raise ConflictError(f"Hospital with code '{payload.code}' already exists.")

    data = payload.model_dump(exclude={"audit"})
    hospital = Hospital(**data)
    db.add(hospital)
    db.flush()

    record_audit_event(
        db,
        action="hospital.registered",
        entity_type="hospital",
        entity_id=hospital.id,
        new_state={
            "code": hospital.code,
            "name": hospital.name,
            "operational_status": hospital.operational_status.value,
            "is_accepting_emergencies": hospital.is_accepting_emergencies,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(hospital)
    return hospital


def list_hospitals(
    db: Session,
    *,
    city: str | None = None,
    operational_status: HospitalOperationalStatus | None = None,
    is_accepting_emergencies: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Hospital], int]:
    stmt = select(Hospital)
    count_stmt = select(func.count(Hospital.id))

    if city is not None:
        stmt = stmt.where(Hospital.city.ilike(city))
        count_stmt = count_stmt.where(Hospital.city.ilike(city))
    if operational_status is not None:
        stmt = stmt.where(Hospital.operational_status == operational_status)
        count_stmt = count_stmt.where(Hospital.operational_status == operational_status)
    if is_accepting_emergencies is not None:
        stmt = stmt.where(Hospital.is_accepting_emergencies == is_accepting_emergencies)
        count_stmt = count_stmt.where(
            Hospital.is_accepting_emergencies == is_accepting_emergencies
        )

    total = db.scalar(count_stmt) or 0
    items = list(db.scalars(stmt.order_by(Hospital.name).limit(limit).offset(offset)))
    return items, total


def get_hospital(db: Session, hospital_id: UUID) -> Hospital:
    hospital = db.get(Hospital, hospital_id)
    if hospital is None:
        raise NotFoundError(f"Hospital '{hospital_id}' not found.")
    return hospital


def update_hospital(
    db: Session, hospital_id: UUID, payload: HospitalUpdate
) -> Hospital:
    hospital = get_hospital(db, hospital_id)
    updates = payload.model_dump(exclude_unset=True, exclude={"audit"})
    previous = {k: getattr(hospital, k) for k in updates}

    for field, value in updates.items():
        setattr(hospital, field, value)

    record_audit_event(
        db,
        action="hospital.updated",
        entity_type="hospital",
        entity_id=hospital.id,
        previous_state={k: str(v) if v is not None else None for k, v in previous.items()},
        new_state={k: str(v) if v is not None else None for k, v in updates.items()},
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(hospital)
    return hospital


def update_hospital_status(
    db: Session,
    hospital_id: UUID,
    payload: HospitalOperationalStatusUpdate,
) -> Hospital:
    hospital = get_hospital(db, hospital_id)
    previous = {
        "operational_status": hospital.operational_status.value,
        "is_accepting_emergencies": hospital.is_accepting_emergencies,
    }

    hospital.operational_status = payload.operational_status
    if payload.is_accepting_emergencies is not None:
        hospital.is_accepting_emergencies = payload.is_accepting_emergencies
    elif payload.operational_status in {
        HospitalOperationalStatus.OFFLINE,
        HospitalOperationalStatus.MAINTENANCE,
        HospitalOperationalStatus.DIVERTING,
    }:
        hospital.is_accepting_emergencies = False

    record_audit_event(
        db,
        action="hospital.status_updated",
        entity_type="hospital",
        entity_id=hospital.id,
        previous_state=previous,
        new_state={
            "operational_status": hospital.operational_status.value,
            "is_accepting_emergencies": hospital.is_accepting_emergencies,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(hospital)
    return hospital
