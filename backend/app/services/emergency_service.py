from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.dependencies.db import commit_or_rollback
from app.models.emergency import Emergency
from app.models.enums import EmergencySeverity, EmergencyStatus
from app.models.patient import Patient
from app.models.user import User
from app.schemas.emergency import EmergencyCreate, EmergencyStatusUpdate
from app.services.audit_service import record_audit_event


def create_emergency(db: Session, payload: EmergencyCreate) -> Emergency:
    existing = db.scalar(
        select(Emergency).where(Emergency.case_number == payload.case_number)
    )
    if existing is not None:
        raise ConflictError(
            f"Emergency with case_number '{payload.case_number}' already exists."
        )

    if payload.patient_id is not None and db.get(Patient, payload.patient_id) is None:
        raise NotFoundError(f"Patient '{payload.patient_id}' not found.")

    if (
        payload.reported_by_user_id is not None
        and db.get(User, payload.reported_by_user_id) is None
    ):
        raise NotFoundError(f"User '{payload.reported_by_user_id}' not found.")

    data = payload.model_dump(exclude={"audit"}, exclude_none=False)
    if data["reported_at"] is None:
        data.pop("reported_at")

    emergency = Emergency(**data)
    db.add(emergency)
    db.flush()

    record_audit_event(
        db,
        action="emergency.created",
        entity_type="emergency",
        entity_id=emergency.id,
        emergency_id=emergency.id,
        new_state={
            "case_number": emergency.case_number,
            "severity": emergency.severity.value,
            "status": emergency.status.value,
            "emergency_type": emergency.emergency_type,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(emergency)
    return emergency


def list_emergencies(
    db: Session,
    *,
    severity: EmergencySeverity | None = None,
    status: EmergencyStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Emergency], int]:
    stmt = select(Emergency)
    count_stmt = select(func.count(Emergency.id))

    if severity is not None:
        stmt = stmt.where(Emergency.severity == severity)
        count_stmt = count_stmt.where(Emergency.severity == severity)
    if status is not None:
        stmt = stmt.where(Emergency.status == status)
        count_stmt = count_stmt.where(Emergency.status == status)

    total = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(
            stmt.order_by(Emergency.reported_at.desc()).limit(limit).offset(offset)
        )
    )
    return items, total


def get_emergency(db: Session, emergency_id: UUID) -> Emergency:
    emergency = db.get(Emergency, emergency_id)
    if emergency is None:
        raise NotFoundError(f"Emergency '{emergency_id}' not found.")
    return emergency


def update_emergency_status(
    db: Session,
    emergency_id: UUID,
    payload: EmergencyStatusUpdate,
) -> Emergency:
    emergency = get_emergency(db, emergency_id)
    previous = {
        "status": emergency.status.value,
        "resolved_at": emergency.resolved_at.isoformat() if emergency.resolved_at else None,
    }

    emergency.status = payload.status
    if payload.resolved_at is not None:
        emergency.resolved_at = payload.resolved_at
    elif payload.status == EmergencyStatus.RESOLVED and emergency.resolved_at is None:
        emergency.resolved_at = datetime.now(timezone.utc)

    record_audit_event(
        db,
        action="emergency.status_updated",
        entity_type="emergency",
        entity_id=emergency.id,
        emergency_id=emergency.id,
        previous_state=previous,
        new_state={
            "status": emergency.status.value,
            "resolved_at": emergency.resolved_at.isoformat()
            if emergency.resolved_at
            else None,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(emergency)
    return emergency
