from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import (
    ConflictError,
    InsufficientResourceError,
    NotFoundError,
    ValidationDomainError,
)
from app.dependencies.db import commit_or_rollback
from app.models.enums import ResourceType
from app.models.hospital import Hospital, HospitalResource
from app.schemas.common import AuditActorContext
from app.schemas.resource import (
    HospitalResourceUpdate,
    ResourceReleaseRequest,
    ResourceReservationRequest,
)
from app.services.audit_service import record_audit_event


def _ensure_hospital_exists(db: Session, hospital_id: UUID) -> Hospital:
    hospital = db.get(Hospital, hospital_id)
    if hospital is None:
        raise NotFoundError(f"Hospital '{hospital_id}' not found.")
    return hospital


def _lock_resource(
    db: Session,
    *,
    hospital_id: UUID | None = None,
    resource_type: ResourceType | None = None,
    resource_id: UUID | None = None,
) -> HospitalResource | None:
    """Fetch a HospitalResource row with SELECT ... FOR UPDATE."""
    stmt = select(HospitalResource).with_for_update()
    if resource_id is not None:
        stmt = stmt.where(HospitalResource.id == resource_id)
    else:
        stmt = stmt.where(
            HospitalResource.hospital_id == hospital_id,
            HospitalResource.resource_type == resource_type,
        )
    return db.scalar(stmt)


def _snapshot(resource: HospitalResource) -> dict[str, int | str]:
    return {
        "resource_type": resource.resource_type.value,
        "total_quantity": resource.total_quantity,
        "available_quantity": resource.available_quantity,
        "reserved_quantity": resource.reserved_quantity,
        "version": resource.version,
    }


def list_hospital_resources(db: Session, hospital_id: UUID) -> list[HospitalResource]:
    _ensure_hospital_exists(db, hospital_id)
    stmt = (
        select(HospitalResource)
        .where(HospitalResource.hospital_id == hospital_id)
        .order_by(HospitalResource.resource_type)
    )
    return list(db.scalars(stmt))


def upsert_hospital_resource(
    db: Session,
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: HospitalResourceUpdate,
) -> HospitalResource:
    _ensure_hospital_exists(db, hospital_id)

    resource = _lock_resource(
        db,
        hospital_id=hospital_id,
        resource_type=resource_type,
    )
    now = datetime.now(timezone.utc)

    if resource is None:
        if payload.expected_version is not None:
            raise NotFoundError(
                f"Resource '{resource_type.value}' not found for hospital '{hospital_id}'."
            )
        resource = HospitalResource(
            hospital_id=hospital_id,
            resource_type=resource_type,
            total_quantity=payload.total_quantity,
            available_quantity=payload.available_quantity,
            reserved_quantity=payload.reserved_quantity,
            notes=payload.notes,
            last_verified_at=now,
        )
        db.add(resource)
        db.flush()
        record_audit_event(
            db,
            action="resource.created",
            entity_type="hospital_resource",
            entity_id=resource.id,
            new_state=_snapshot(resource),
            audit=payload.audit,
        )
    else:
        if (
            payload.expected_version is not None
            and resource.version != payload.expected_version
        ):
            raise ConflictError(
                "Resource version mismatch; refresh inventory and retry.",
                error_code="version_mismatch",
            )
        previous = _snapshot(resource)
        resource.total_quantity = payload.total_quantity
        resource.available_quantity = payload.available_quantity
        resource.reserved_quantity = payload.reserved_quantity
        if payload.notes is not None:
            resource.notes = payload.notes
        resource.last_verified_at = now
        db.flush()
        record_audit_event(
            db,
            action="resource.updated",
            entity_type="hospital_resource",
            entity_id=resource.id,
            previous_state=previous,
            new_state=_snapshot(resource),
            audit=payload.audit,
        )

    commit_or_rollback(db)
    db.refresh(resource)
    return resource


def reserve_resource_in_tx(
    db: Session,
    *,
    quantity: int,
    hospital_id: UUID | None = None,
    resource_type: ResourceType | None = None,
    resource_id: UUID | None = None,
    expected_version: int | None = None,
    emergency_id: UUID | None = None,
    reason: str | None = None,
    audit: AuditActorContext | None = None,
) -> HospitalResource:
    """Atomically reserve quantity within an active transaction (no commit)."""
    if quantity <= 0:
        raise ValidationDomainError("Reservation quantity must be greater than zero.")

    resource = _lock_resource(
        db,
        hospital_id=hospital_id,
        resource_type=resource_type,
        resource_id=resource_id,
    )
    if resource is None:
        raise NotFoundError("Hospital resource not found.")

    if expected_version is not None and resource.version != expected_version:
        raise ConflictError(
            "Resource version mismatch during revalidation. Please retry.",
            error_code="version_mismatch",
        )

    if resource.available_quantity < quantity:
        raise InsufficientResourceError(
            f"Insufficient '{resource.resource_type.value}' availability: "
            f"requested {quantity}, available {resource.available_quantity}."
        )

    previous = _snapshot(resource)
    resource.available_quantity -= quantity
    resource.reserved_quantity += quantity
    resource.last_verified_at = datetime.now(timezone.utc)
    db.flush()

    record_audit_event(
        db,
        action="resource.reserved",
        entity_type="hospital_resource",
        entity_id=resource.id,
        emergency_id=emergency_id,
        previous_state=previous,
        new_state=_snapshot(resource),
        metadata_json={"quantity": quantity, "reason": reason} if reason else {"quantity": quantity},
        audit=audit,
    )
    return resource


def release_resource_in_tx(
    db: Session,
    *,
    quantity: int,
    hospital_id: UUID | None = None,
    resource_type: ResourceType | None = None,
    resource_id: UUID | None = None,
    expected_version: int | None = None,
    emergency_id: UUID | None = None,
    reason: str | None = None,
    audit: AuditActorContext | None = None,
) -> HospitalResource:
    """Atomically release reserved quantity back to available within an active transaction."""
    if quantity <= 0:
        raise ValidationDomainError("Release quantity must be greater than zero.")

    resource = _lock_resource(
        db,
        hospital_id=hospital_id,
        resource_type=resource_type,
        resource_id=resource_id,
    )
    if resource is None:
        raise NotFoundError("Hospital resource not found.")

    if expected_version is not None and resource.version != expected_version:
        raise ConflictError(
            "Resource version mismatch during release. Please retry.",
            error_code="version_mismatch",
        )

    if resource.reserved_quantity < quantity:
        raise ConflictError(
            f"Cannot release {quantity} units of '{resource.resource_type.value}'; "
            f"only {resource.reserved_quantity} reserved."
        )

    previous = _snapshot(resource)
    resource.reserved_quantity -= quantity
    resource.available_quantity += quantity
    resource.last_verified_at = datetime.now(timezone.utc)
    db.flush()

    record_audit_event(
        db,
        action="resource.released",
        entity_type="hospital_resource",
        entity_id=resource.id,
        emergency_id=emergency_id,
        previous_state=previous,
        new_state=_snapshot(resource),
        metadata_json={"quantity": quantity, "reason": reason} if reason else {"quantity": quantity},
        audit=audit,
    )
    return resource


def reserve_resource(
    db: Session,
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: ResourceReservationRequest,
) -> HospitalResource:
    resource = reserve_resource_in_tx(
        db,
        hospital_id=hospital_id,
        resource_type=resource_type,
        quantity=payload.quantity,
        expected_version=payload.expected_version,
        emergency_id=payload.emergency_id,
        reason=payload.reason,
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(resource)
    return resource


def release_resource(
    db: Session,
    hospital_id: UUID,
    resource_type: ResourceType,
    payload: ResourceReleaseRequest,
) -> HospitalResource:
    resource = release_resource_in_tx(
        db,
        hospital_id=hospital_id,
        resource_type=resource_type,
        quantity=payload.quantity,
        expected_version=payload.expected_version,
        emergency_id=payload.emergency_id,
        reason=payload.reason,
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(resource)
    return resource
