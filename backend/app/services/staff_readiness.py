"""Staff readiness evaluation helpers (standalone; does not alter existing API routes).

Readiness tiers and default scoring weights:
  - available    : immediate readiness     (weight = 1.0)
  - on_call      : conditional/weighted    (weight = 0.6; NOT excluded by is_on_duty=True)
  - on_duty_busy : reduced readiness       (weight = 0.35)
  - off_shift    : unavailable             (weight = 0.0)

Shift coverage uses the half-open UTC interval:
  shift_start_at <= reported_at < shift_end_at
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from app.models.enums import StaffAvailabilityStatus, StaffRole
from app.models.hospital_staff import HospitalStaff

READINESS_WEIGHTS: dict[StaffAvailabilityStatus, float] = {
    StaffAvailabilityStatus.AVAILABLE: 1.0,
    StaffAvailabilityStatus.ON_CALL: 0.6,
    StaffAvailabilityStatus.ON_DUTY_BUSY: 0.35,
    StaffAvailabilityStatus.OFF_SHIFT: 0.0,
}

READINESS_TIERS: dict[StaffAvailabilityStatus, str] = {
    StaffAvailabilityStatus.AVAILABLE: "immediate",
    StaffAvailabilityStatus.ON_CALL: "conditional",
    StaffAvailabilityStatus.ON_DUTY_BUSY: "reduced",
    StaffAvailabilityStatus.OFF_SHIFT: "unavailable",
}


def validate_duty_combination(
    availability_status: StaffAvailabilityStatus,
    is_on_duty: bool,
) -> bool:
    """Mirror ck_hospital_staff_duty_consistency in Python."""
    if availability_status in {
        StaffAvailabilityStatus.AVAILABLE,
        StaffAvailabilityStatus.ON_DUTY_BUSY,
    }:
        return is_on_duty is True
    return is_on_duty is False


def validate_shift_window(
    shift_start_at: datetime | None,
    shift_end_at: datetime | None,
) -> bool:
    """Mirror ck_hospital_staff_shift_window in Python."""
    if shift_start_at is None and shift_end_at is None:
        return True
    if shift_start_at is None or shift_end_at is None:
        return False
    return shift_end_at > shift_start_at


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return dt.astimezone(timezone.utc)


def is_shift_covering(staff: HospitalStaff, reported_at: datetime) -> bool:
    """Return True iff shift_start_at <= reported_at < shift_end_at (UTC half-open)."""
    if staff.shift_start_at is None or staff.shift_end_at is None:
        return False
    ts = _as_utc(reported_at)
    start = _as_utc(staff.shift_start_at)
    end = _as_utc(staff.shift_end_at)
    return start <= ts < end


@dataclass(frozen=True)
class StaffReadinessAssessment:
    staff_id: UUID
    staff_role: StaffRole
    availability_status: StaffAvailabilityStatus
    tier: str
    weight: float
    covers_emergency_time: bool


def evaluate_staff_readiness(
    staff: HospitalStaff,
    reported_at: datetime,
) -> StaffReadinessAssessment:
    """Evaluate a single staff member's readiness at emergency reported_at.

    Note: on_call staff have is_on_duty=False in the database and are intentionally
    NOT excluded from conditional/weighted readiness when their shift window covers
    the emergency timestamp (or when no rigid shift bounds are assigned to on-call).
    """
    status = staff.availability_status
    covers = is_shift_covering(staff, reported_at)

    if status == StaffAvailabilityStatus.OFF_SHIFT:
        return StaffReadinessAssessment(
            staff_id=staff.id,
            staff_role=staff.staff_role,
            availability_status=status,
            tier=READINESS_TIERS[status],
            weight=0.0,
            covers_emergency_time=covers,
        )

    if status == StaffAvailabilityStatus.ON_CALL:
        # On-call staff remain conditionally eligible even though is_on_duty is False.
        active_window = covers or (
            staff.shift_start_at is None and staff.shift_end_at is None
        )
        return StaffReadinessAssessment(
            staff_id=staff.id,
            staff_role=staff.staff_role,
            availability_status=status,
            tier=READINESS_TIERS[status],
            weight=READINESS_WEIGHTS[status] if active_window else 0.0,
            covers_emergency_time=covers,
        )

    # available / on_duty_busy require active shift coverage at reported_at.
    return StaffReadinessAssessment(
        staff_id=staff.id,
        staff_role=staff.staff_role,
        availability_status=status,
        tier=READINESS_TIERS[status],
        weight=READINESS_WEIGHTS[status] if covers else 0.0,
        covers_emergency_time=covers,
    )


def build_ready_staff_query(
    hospital_id: UUID,
    reported_at: datetime,
    *,
    roles: Iterable[StaffRole] | None = None,
    include_on_call: bool = True,
    include_on_duty_busy: bool = False,
) -> Select[tuple[HospitalStaff]]:
    """Build SQLAlchemy query for hospital staff ready at emergency reported_at.

    Crucially does NOT apply a blanket `is_on_duty == True` filter, so `on_call`
    staff are preserved for conditional/weighted readiness.
    """
    ts = _as_utc(reported_at)
    shift_active = and_(
        HospitalStaff.shift_start_at.is_not(None),
        HospitalStaff.shift_end_at.is_not(None),
        HospitalStaff.shift_start_at <= ts,
        ts < HospitalStaff.shift_end_at,
    )

    conditions = [
        and_(
            HospitalStaff.availability_status == StaffAvailabilityStatus.AVAILABLE,
            HospitalStaff.is_on_duty.is_(True),
            shift_active,
        )
    ]
    if include_on_duty_busy:
        conditions.append(
            and_(
                HospitalStaff.availability_status
                == StaffAvailabilityStatus.ON_DUTY_BUSY,
                HospitalStaff.is_on_duty.is_(True),
                shift_active,
            )
        )
    if include_on_call:
        conditions.append(
            and_(
                HospitalStaff.availability_status == StaffAvailabilityStatus.ON_CALL,
                or_(
                    shift_active,
                    and_(
                        HospitalStaff.shift_start_at.is_(None),
                        HospitalStaff.shift_end_at.is_(None),
                    ),
                ),
            )
        )

    stmt = select(HospitalStaff).where(
        HospitalStaff.hospital_id == hospital_id,
        or_(*conditions),
    )
    if roles is not None:
        stmt = stmt.where(HospitalStaff.staff_role.in_(list(roles)))
    return stmt


def list_ready_staff(
    db: Session,
    hospital_id: UUID,
    reported_at: datetime,
    *,
    roles: Iterable[StaffRole] | None = None,
    include_on_call: bool = True,
    include_on_duty_busy: bool = False,
) -> list[StaffReadinessAssessment]:
    stmt = build_ready_staff_query(
        hospital_id,
        reported_at,
        roles=roles,
        include_on_call=include_on_call,
        include_on_duty_busy=include_on_duty_busy,
    )
    rows = db.scalars(stmt)
    return [evaluate_staff_readiness(s, reported_at) for s in rows]
