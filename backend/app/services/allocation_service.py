from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.dependencies.db import commit_or_rollback
from app.models.allocation import Allocation, HospitalResponse
from app.models.ambulance import Ambulance
from app.models.audit_log import AuditLog
from app.models.emergency import Emergency
from app.models.enums import (
    AllocationStatus,
    AmbulanceStatus,
    EmergencyStatus,
    HospitalOperationalStatus,
    HospitalResponseDecision,
)
from app.models.hospital import Hospital, HospitalResource
from app.models.user import User
from app.schemas.allocation import AllocationCreate, AllocationDecisionRequest
from app.services.audit_service import record_audit_event
from app.services.resource_service import (
    release_resource_in_tx,
    reserve_resource_in_tx,
)

ACTIVE_ALLOCATION_STATUSES = {
    AllocationStatus.PENDING,
    AllocationStatus.RESERVED,
    AllocationStatus.CONFIRMED,
    AllocationStatus.EN_ROUTE,
    AllocationStatus.ARRIVED,
}

TERMINAL_ALLOCATION_STATUSES = {
    AllocationStatus.REJECTED,
    AllocationStatus.CANCELLED,
    AllocationStatus.EXPIRED,
    AllocationStatus.COMPLETED,
}


def create_allocation(db: Session, payload: AllocationCreate) -> Allocation:
    emergency = db.get(Emergency, payload.emergency_id)
    if emergency is None:
        raise NotFoundError(f"Emergency '{payload.emergency_id}' not found.")

    hospital = db.get(Hospital, payload.hospital_id)
    if hospital is None:
        raise NotFoundError(f"Hospital '{payload.hospital_id}' not found.")

    if not hospital.is_accepting_emergencies or hospital.operational_status in {
        HospitalOperationalStatus.OFFLINE,
        HospitalOperationalStatus.MAINTENANCE,
        HospitalOperationalStatus.DIVERTING,
    }:
        raise ConflictError(
            f"Hospital '{hospital.id}' is not currently accepting emergencies.",
            error_code="hospital_unavailable",
        )

    existing_active = db.scalar(
        select(Allocation).where(
            Allocation.emergency_id == payload.emergency_id,
            Allocation.status.in_(ACTIVE_ALLOCATION_STATUSES),
        )
    )
    if existing_active is not None:
        raise ConflictError(
            f"Emergency '{payload.emergency_id}' already has an active allocation.",
            error_code="active_allocation_exists",
        )

    if payload.ambulance_id is not None:
        ambulance = db.scalar(
            select(Ambulance)
            .where(Ambulance.id == payload.ambulance_id)
            .with_for_update()
        )
        if ambulance is None:
            raise NotFoundError(f"Ambulance '{payload.ambulance_id}' not found.")
        if ambulance.status != AmbulanceStatus.AVAILABLE:
            raise ConflictError(
                f"Ambulance '{ambulance.id}' is not available (status: {ambulance.status.value}).",
                error_code="ambulance_unavailable",
            )

    if (
        payload.created_by_user_id is not None
        and db.get(User, payload.created_by_user_id) is None
    ):
        raise NotFoundError(f"User '{payload.created_by_user_id}' not found.")

    now = datetime.now(timezone.utc)
    revalidation_version: int | None = None
    revalidated_at: datetime | None = None
    allocation_status = AllocationStatus.PENDING

    if payload.resource_id is not None:
        resource_ref = db.get(HospitalResource, payload.resource_id)
        if resource_ref is None:
            raise NotFoundError(f"Hospital resource '{payload.resource_id}' not found.")
        if resource_ref.hospital_id != payload.hospital_id:
            raise ValidationDomainError(
                "Selected resource does not belong to the target hospital."
            )

        if payload.reserve_resource:
            locked_resource = reserve_resource_in_tx(
                db,
                resource_id=payload.resource_id,
                quantity=payload.quantity_allocated,
                expected_version=payload.expected_resource_version,
                emergency_id=payload.emergency_id,
                reason="allocation_reservation",
                audit=payload.audit,
            )
            revalidation_version = locked_resource.version
            revalidated_at = now
            allocation_status = AllocationStatus.RESERVED

    allocation = Allocation(
        emergency_id=payload.emergency_id,
        hospital_id=payload.hospital_id,
        resource_id=payload.resource_id,
        ambulance_id=payload.ambulance_id,
        created_by_user_id=payload.created_by_user_id,
        quantity_allocated=payload.quantity_allocated,
        status=allocation_status,
        priority_score=payload.priority_score,
        distance_km=payload.distance_km,
        estimated_eta_minutes=payload.estimated_eta_minutes,
        rationale=payload.rationale,
        revalidation_version=revalidation_version,
        revalidated_at=revalidated_at,
        reservation_expires_at=payload.reservation_expires_at,
        allocated_at=now,
    )
    db.add(allocation)
    db.flush()

    if emergency.status in {
        EmergencyStatus.REPORTED,
        EmergencyStatus.TRIAGED,
        EmergencyStatus.ALLOCATING,
    }:
        emergency.status = EmergencyStatus.ALLOCATED

    record_audit_event(
        db,
        action="allocation.created",
        entity_type="allocation",
        entity_id=allocation.id,
        emergency_id=allocation.emergency_id,
        new_state={
            "hospital_id": str(allocation.hospital_id),
            "resource_id": str(allocation.resource_id) if allocation.resource_id else None,
            "ambulance_id": str(allocation.ambulance_id) if allocation.ambulance_id else None,
            "quantity_allocated": allocation.quantity_allocated,
            "status": allocation.status.value,
            "revalidation_version": allocation.revalidation_version,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(allocation)
    return allocation


def list_allocations(
    db: Session,
    *,
    emergency_id: UUID | None = None,
    hospital_id: UUID | None = None,
    status: AllocationStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Allocation], int]:
    stmt = select(Allocation)
    count_stmt = select(func.count(Allocation.id))

    if emergency_id is not None:
        stmt = stmt.where(Allocation.emergency_id == emergency_id)
        count_stmt = count_stmt.where(Allocation.emergency_id == emergency_id)
    if hospital_id is not None:
        stmt = stmt.where(Allocation.hospital_id == hospital_id)
        count_stmt = count_stmt.where(Allocation.hospital_id == hospital_id)
    if status is not None:
        stmt = stmt.where(Allocation.status == status)
        count_stmt = count_stmt.where(Allocation.status == status)

    total = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(
            stmt.order_by(Allocation.allocated_at.desc()).limit(limit).offset(offset)
        )
    )
    return items, total


def get_allocation(db: Session, allocation_id: UUID) -> Allocation:
    allocation = db.get(Allocation, allocation_id)
    if allocation is None:
        raise NotFoundError(f"Allocation '{allocation_id}' not found.")
    return allocation


def record_hospital_decision(
    db: Session,
    allocation_id: UUID,
    payload: AllocationDecisionRequest,
) -> tuple[Allocation, HospitalResponse]:
    allocation = db.scalar(
        select(Allocation).where(Allocation.id == allocation_id).with_for_update()
    )
    if allocation is None:
        raise NotFoundError(f"Allocation '{allocation_id}' not found.")

    if allocation.status in TERMINAL_ALLOCATION_STATUSES:
        raise ValidationDomainError(
            f"Cannot record hospital decision on allocation in status '{allocation.status.value}'."
        )

    if (
        payload.responded_by_user_id is not None
        and db.get(User, payload.responded_by_user_id) is None
    ):
        raise NotFoundError(f"User '{payload.responded_by_user_id}' not found.")

    now = datetime.now(timezone.utc)
    previous_status = allocation.status

    response_record = HospitalResponse(
        allocation_id=allocation.id,
        hospital_id=allocation.hospital_id,
        responded_by_user_id=payload.responded_by_user_id,
        decision=payload.decision,
        reason=payload.reason,
        conditions=payload.conditions,
        confirmed_eta_minutes=payload.confirmed_eta_minutes,
        responded_at=now,
    )
    db.add(response_record)

    if payload.decision in {
        HospitalResponseDecision.ACCEPTED,
        HospitalResponseDecision.CONDITIONAL,
    }:
        allocation.status = AllocationStatus.CONFIRMED
        allocation.confirmed_at = now
        if payload.confirmed_eta_minutes is not None:
            allocation.estimated_eta_minutes = payload.confirmed_eta_minutes
        action = (
            "allocation.accepted"
            if payload.decision == HospitalResponseDecision.ACCEPTED
            else "allocation.conditionally_accepted"
        )
    else:
        allocation.status = AllocationStatus.REJECTED
        if allocation.resource_id is not None and previous_status in {
            AllocationStatus.RESERVED,
            AllocationStatus.CONFIRMED,
        }:
            release_resource_in_tx(
                db,
                resource_id=allocation.resource_id,
                quantity=allocation.quantity_allocated,
                emergency_id=allocation.emergency_id,
                reason=payload.reason or "hospital_rejected",
                audit=payload.audit,
            )
        emergency = db.get(Emergency, allocation.emergency_id)
        if emergency is not None and emergency.status == EmergencyStatus.ALLOCATED:
            emergency.status = EmergencyStatus.ALLOCATING
        action = "allocation.rejected"

    db.flush()

    record_audit_event(
        db,
        action=action,
        entity_type="allocation",
        entity_id=allocation.id,
        emergency_id=allocation.emergency_id,
        previous_state={"status": previous_status.value},
        new_state={
            "status": allocation.status.value,
            "decision": payload.decision.value,
            "reason": payload.reason,
        },
        audit=payload.audit,
    )
    commit_or_rollback(db)
    db.refresh(allocation)
    db.refresh(response_record)
    return allocation, response_record


def list_allocation_audit_logs(
    db: Session,
    allocation_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[AuditLog], int]:
    get_allocation(db, allocation_id)
    stmt = select(AuditLog).where(
        AuditLog.entity_type == "allocation",
        AuditLog.entity_id == allocation_id,
    )
    count_stmt = select(func.count(AuditLog.id)).where(
        AuditLog.entity_type == "allocation",
        AuditLog.entity_id == allocation_id,
    )
    total = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset))
    )
    return items, total
