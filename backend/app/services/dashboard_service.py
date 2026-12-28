from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.allocation import Allocation
from app.models.ambulance import Ambulance
from app.models.emergency import Emergency
from app.models.hospital import Hospital, HospitalResource
from app.schemas.dashboard import DashboardSummaryResponse


def get_dashboard_summary(db: Session) -> DashboardSummaryResponse:
    total_hospitals = db.scalar(select(func.count(Hospital.id))) or 0
    accepting_hospitals = (
        db.scalar(
            select(func.count(Hospital.id)).where(
                Hospital.is_accepting_emergencies.is_(True)
            )
        )
        or 0
    )

    total_emergencies = db.scalar(select(func.count(Emergency.id))) or 0
    emergencies_by_status = {
        row[0].value: int(row[1])
        for row in db.execute(
            select(Emergency.status, func.count(Emergency.id)).group_by(Emergency.status)
        )
    }
    emergencies_by_severity = {
        row[0].value: int(row[1])
        for row in db.execute(
            select(Emergency.severity, func.count(Emergency.id)).group_by(
                Emergency.severity
            )
        )
    }

    total_ambulances = db.scalar(select(func.count(Ambulance.id))) or 0
    ambulances_by_status = {
        row[0].value: int(row[1])
        for row in db.execute(
            select(Ambulance.status, func.count(Ambulance.id)).group_by(Ambulance.status)
        )
    }

    total_allocations = db.scalar(select(func.count(Allocation.id))) or 0
    allocations_by_status = {
        row[0].value: int(row[1])
        for row in db.execute(
            select(Allocation.status, func.count(Allocation.id)).group_by(
                Allocation.status
            )
        )
    }

    resource_rows = db.execute(
        select(
            HospitalResource.resource_type,
            func.coalesce(func.sum(HospitalResource.available_quantity), 0),
            func.coalesce(func.sum(HospitalResource.reserved_quantity), 0),
        ).group_by(HospitalResource.resource_type)
    ).all()

    resources_available_by_type = {row[0].value: int(row[1]) for row in resource_rows}
    resources_reserved_by_type = {row[0].value: int(row[2]) for row in resource_rows}

    return DashboardSummaryResponse(
        total_hospitals=total_hospitals,
        accepting_hospitals=accepting_hospitals,
        total_emergencies=total_emergencies,
        emergencies_by_status=emergencies_by_status,
        emergencies_by_severity=emergencies_by_severity,
        total_ambulances=total_ambulances,
        ambulances_by_status=ambulances_by_status,
        total_allocations=total_allocations,
        allocations_by_status=allocations_by_status,
        resources_available_by_type=resources_available_by_type,
        resources_reserved_by_type=resources_reserved_by_type,
    )
