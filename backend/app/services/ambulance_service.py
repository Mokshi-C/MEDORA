from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.dependencies.db import commit_or_rollback
from app.models.ambulance import Ambulance
from app.models.enums import AmbulanceStatus
from app.models.hospital import Hospital
from app.models.user import User
from app.schemas.ambulance import (
    AmbulanceCreate,
    AmbulanceLocationUpdate,
    AmbulanceStatusUpdate,
)
from app.services.audit_service import record_audit_event


def create_ambulance(db: Session, payload: AmbulanceCreate) -> Ambulance:
    existing = db.scalar(
        select(Ambulance).where(Ambulance.vehicle_number == payload.vehicle_number)
    )
    if existing is not None:
        raise ConflictError(
            f"Ambulance with vehicle_number '{payload.vehicle_number}' already exists."
        )

    if payload.call_sign is not None:
        existing_cs = db.scalar(
            select(Ambulance).where(Ambulance.call_sign == payload.call_sign)
        )
        if existing_cs is not None:
            raise ConflictError(
                f"Ambulance with call_sign '{payload.call_sign}' already exists."
            )

    if (
        payload.home_hospital_id is not None
        and db.get(Hospital, payload.home_hospital_id) is None
    ):
        raise NotFoundError(f"Hospital '{payload.home_hospital_id}' not found.")

    if (
        payload.assigned_paramedic_id is not None
        and db.get(User, payload.assigned_paramedic_id) is None
    ):
        raise NotFoundError(f"User '{payload.assigned_paramedic_id}' not found.")

    data = payload.model_dump(exclude={"audit"})
    if (
        payload.current_latitude is not None
        and payload.current_longitude is not None
    ):
        data["last_location_at"] = datetime.now(timezone.utc)

    ambulance = Ambulance(**data)
    db.add(ambulance)
    db.flush()

    record_audit_event(
        db,
        action="ambulance.registered",
        entity_type="ambulance",
        entity_id=ambulance.id,
        new_state={
            "vehicle_number": ambulance.vehicle_number,
            "ambulance_type": ambulance.ambulance_type.value,
            "status": ambulance.status.value,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(ambulance)
    return ambulance


def list_ambulances(
    db: Session,
    *,
    status: AmbulanceStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Ambulance], int]:
    stmt = select(Ambulance)
    count_stmt = select(func.count(Ambulance.id))

    if status is not None:
        stmt = stmt.where(Ambulance.status == status)
        count_stmt = count_stmt.where(Ambulance.status == status)

    total = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(stmt.order_by(Ambulance.vehicle_number).limit(limit).offset(offset))
    )
    return items, total


def get_ambulance(db: Session, ambulance_id: UUID) -> Ambulance:
    ambulance = db.get(Ambulance, ambulance_id)
    if ambulance is None:
        raise NotFoundError(f"Ambulance '{ambulance_id}' not found.")
    return ambulance


def update_ambulance_status(
    db: Session,
    ambulance_id: UUID,
    payload: AmbulanceStatusUpdate,
) -> Ambulance:
    ambulance = get_ambulance(db, ambulance_id)
    previous = {"status": ambulance.status.value}
    ambulance.status = payload.status

    record_audit_event(
        db,
        action="ambulance.status_updated",
        entity_type="ambulance",
        entity_id=ambulance.id,
        previous_state=previous,
        new_state={"status": ambulance.status.value},
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(ambulance)
    return ambulance


def update_ambulance_location(
    db: Session,
    ambulance_id: UUID,
    payload: AmbulanceLocationUpdate,
) -> Ambulance:
    ambulance = get_ambulance(db, ambulance_id)
    ambulance.current_latitude = payload.current_latitude
    ambulance.current_longitude = payload.current_longitude
    ambulance.last_location_at = payload.last_location_at or datetime.now(timezone.utc)

    record_audit_event(
        db,
        action="ambulance.location_updated",
        entity_type="ambulance",
        entity_id=ambulance.id,
        new_state={
            "current_latitude": str(ambulance.current_latitude),
            "current_longitude": str(ambulance.current_longitude),
            "last_location_at": ambulance.last_location_at.isoformat(),
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(ambulance)
    return ambulance
