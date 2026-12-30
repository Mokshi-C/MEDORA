"""Offline verification suite for MediFlow AI backend APIs.

Does not touch Supabase PostgreSQL or run Alembic migrations.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError

from app.core.errors import (
    ConflictError,
    InsufficientResourceError,
    NotFoundError,
    ValidationDomainError,
)
from app.dependencies.db import get_db
from app.main import app
from app.models.allocation import Allocation
from app.models.ambulance import Ambulance
from app.models.emergency import Emergency
from app.models.enums import (
    AllocationStatus,
    AmbulanceStatus,
    AmbulanceType,
    EmergencySeverity,
    EmergencyStatus,
    HospitalOperationalStatus,
    HospitalResponseDecision,
    PatientSex,
    ResourceType,
)
from app.models.hospital import Hospital, HospitalResource
from app.schemas import (
    AllocationCreate,
    AllocationDecisionRequest,
    AmbulanceCreate,
    EmergencyCreate,
    HospitalCreate,
    HospitalOperationalStatusUpdate,
    HospitalResourceUpdate,
    PatientCreate,
    ResourceReleaseRequest,
    ResourceReservationRequest,
)
from app.services import (
    allocation_service,
    ambulance_service,
    emergency_service,
    hospital_service,
    resource_service,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _make_hospital(**overrides) -> Hospital:
    defaults = dict(
        id=uuid.uuid4(),
        name="City General",
        code="CGH-01",
        address="100 Main St",
        city="Bengaluru",
        state="KA",
        postal_code="560001",
        latitude=Decimal("12.971600"),
        longitude=Decimal("77.594600"),
        operational_status=HospitalOperationalStatus.ACTIVE,
        is_accepting_emergencies=True,
        created_at=_now(),
        updated_at=_now(),
    )
    defaults.update(overrides)
    return Hospital(**defaults)


def _make_resource(hospital_id: uuid.UUID, **overrides) -> HospitalResource:
    defaults = dict(
        id=uuid.uuid4(),
        hospital_id=hospital_id,
        resource_type=ResourceType.ICU_BED,
        total_quantity=10,
        available_quantity=4,
        reserved_quantity=2,
        version=3,
        created_at=_now(),
        updated_at=_now(),
    )
    defaults.update(overrides)
    return HospitalResource(**defaults)


def _make_emergency(**overrides) -> Emergency:
    defaults = dict(
        id=uuid.uuid4(),
        case_number="EM-1001",
        emergency_type="cardiac_arrest",
        severity=EmergencySeverity.CRITICAL,
        status=EmergencyStatus.REPORTED,
        pickup_latitude=Decimal("12.971600"),
        pickup_longitude=Decimal("77.594600"),
        needs_icu=True,
        needs_ventilator=False,
        needs_oxygen=True,
        reported_at=_now(),
        created_at=_now(),
        updated_at=_now(),
    )
    defaults.update(overrides)
    return Emergency(**defaults)


def _make_db_session() -> MagicMock:
    db = MagicMock()
    db.added = []

    def _add(obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        now = _now()
        if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if hasattr(obj, "updated_at") and getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        db.added.append(obj)

    db.add.side_effect = _add
    return db


def test_health_and_openapi_routes():
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/docs").status_code == 200

    paths = set(app.openapi()["paths"].keys())
    expected = {
        "/api/v1/hospitals",
        "/api/v1/hospitals/{hospital_id}",
        "/api/v1/hospitals/{hospital_id}/status",
        "/api/v1/resources/hospitals/{hospital_id}",
        "/api/v1/resources/hospitals/{hospital_id}/{resource_type}",
        "/api/v1/resources/hospitals/{hospital_id}/{resource_type}/reserve",
        "/api/v1/resources/hospitals/{hospital_id}/{resource_type}/release",
        "/api/v1/patients",
        "/api/v1/patients/{patient_id}",
        "/api/v1/emergencies",
        "/api/v1/emergencies/{emergency_id}",
        "/api/v1/emergencies/{emergency_id}/status",
        "/api/v1/ambulances",
        "/api/v1/ambulances/{ambulance_id}",
        "/api/v1/ambulances/{ambulance_id}/status",
        "/api/v1/ambulances/{ambulance_id}/location",
        "/api/v1/allocations",
        "/api/v1/allocations/{allocation_id}",
        "/api/v1/allocations/{allocation_id}/decision",
        "/api/v1/allocations/{allocation_id}/audit-logs",
        "/api/v1/dashboard/summary",
    }
    assert expected.issubset(paths)


def test_schema_validation_rejects_invalid_inputs():
    with pytest.raises(ValidationError):
        HospitalResourceUpdate(total_quantity=5, available_quantity=4, reserved_quantity=2)
    with pytest.raises(ValidationError):
        HospitalResourceUpdate(total_quantity=-1, available_quantity=0, reserved_quantity=0)
    with pytest.raises(ValidationError):
        ResourceReservationRequest(quantity=0)
    with pytest.raises(ValidationError):
        ResourceReleaseRequest(quantity=-3)
    with pytest.raises(ValidationError):
        HospitalCreate(
            name="Bad Coords",
            code="BC-1",
            address="Addr",
            city="City",
            state="State",
            latitude=Decimal("95"),
            longitude=Decimal("0"),
        )
    with pytest.raises(ValidationError):
        PatientCreate(age=151)
    with pytest.raises(ValidationError):
        EmergencyCreate(
            case_number="EM-BAD",
            emergency_type="trauma",
            severity=EmergencySeverity.HIGH,
            pickup_latitude=Decimal("10"),
            pickup_longitude=Decimal("200"),
        )
    with pytest.raises(ValidationError):
        AllocationCreate(
            emergency_id=uuid.uuid4(),
            hospital_id=uuid.uuid4(),
            quantity_allocated=0,
        )
    # Extra unknown field rejected
    with pytest.raises(ValidationError):
        PatientCreate(full_name="Test", password="secret")  # type: ignore[call-arg]


def test_error_handlers_do_not_leak_internals():
    def _raise_integrity():
        raise IntegrityError("INSERT INTO secret", {"pw": "hidden"}, Exception("boom"))

    def _raise_operational():
        raise OperationalError("SELECT 1", {}, Exception("db secret"))

    def _raise_stale():
        raise StaleDataError("stale row")

    for exc_factory, expected_status, expected_code in [
        (_raise_integrity, 409, "integrity_conflict"),
        (_raise_operational, 503, "database_unavailable"),
        (_raise_stale, 409, "concurrent_modification"),
    ]:
        db = MagicMock()
        db.get.side_effect = lambda *_a, _f=exc_factory, **_k: _f()
        app.dependency_overrides[get_db] = lambda _db=db: (yield _db)
        try:
            client = TestClient(app, raise_server_exceptions=False)
            resp = client.get(f"/api/v1/hospitals/{uuid.uuid4()}")
            assert resp.status_code == expected_status
            body = resp.json()
            assert body["code"] == expected_code
            assert "secret" not in body["detail"].lower()
            assert "insert" not in body["detail"].lower()
        finally:
            app.dependency_overrides.clear()


def test_hospital_status_auto_stops_accepting_on_divert():
    db = _make_db_session()
    hospital = _make_hospital()
    db.get.return_value = hospital

    updated = hospital_service.update_hospital_status(
        db,
        hospital.id,
        HospitalOperationalStatusUpdate(
            operational_status=HospitalOperationalStatus.DIVERTING
        ),
    )
    assert updated.operational_status == HospitalOperationalStatus.DIVERTING
    assert updated.is_accepting_emergencies is False
    assert db.commit.called
    assert any(getattr(o, "action", None) == "hospital.status_updated" for o in db.added)


def test_resource_reserve_release_and_over_allocation_guard():
    db = _make_db_session()
    hospital_id = uuid.uuid4()
    resource = _make_resource(hospital_id, available_quantity=2, reserved_quantity=1, version=3)
    db.scalar.return_value = resource

    # Version mismatch rejected
    with pytest.raises(ConflictError) as exc_ver:
        resource_service.reserve_resource_in_tx(
            db, resource_id=resource.id, quantity=1, expected_version=2
        )
    assert exc_ver.value.error_code == "version_mismatch"

    # Over-allocation rejected
    with pytest.raises(InsufficientResourceError):
        resource_service.reserve_resource_in_tx(
            db, resource_id=resource.id, quantity=3, expected_version=3
        )

    # Valid reservation updates counts
    reserved = resource_service.reserve_resource_in_tx(
        db, resource_id=resource.id, quantity=2, expected_version=3
    )
    assert reserved.available_quantity == 0
    assert reserved.reserved_quantity == 3

    # Release restores availability
    released = resource_service.release_resource_in_tx(
        db, resource_id=resource.id, quantity=1
    )
    assert released.available_quantity == 1
    assert released.reserved_quantity == 2

    # Releasing more than reserved rejected
    with pytest.raises(ConflictError):
        resource_service.release_resource_in_tx(
            db, resource_id=resource.id, quantity=5
        )


def test_allocation_create_and_reject_releases_resource_and_audits():
    db = _make_db_session()
    hospital = _make_hospital()
    resource = _make_resource(hospital.id, available_quantity=3, reserved_quantity=0, version=1)
    emergency = _make_emergency()
    ambulance = Ambulance(
        id=uuid.uuid4(),
        vehicle_number="KA-01-AMB-9",
        ambulance_type=AmbulanceType.ICU,
        status=AmbulanceStatus.AVAILABLE,
        has_ventilator=True,
        has_oxygen=True,
        has_defibrillator=True,
        created_at=_now(),
        updated_at=_now(),
    )

    def _get(model, obj_id):
        mapping = {
            (Emergency, emergency.id): emergency,
            (Hospital, hospital.id): hospital,
            (HospitalResource, resource.id): resource,
        }
        return mapping.get((model, obj_id))

    db.get.side_effect = _get
    # scalar calls: existing_active=None, ambulance, locked_resource
    db.scalar.side_effect = [None, ambulance, resource]

    allocation = allocation_service.create_allocation(
        db,
        AllocationCreate(
            emergency_id=emergency.id,
            hospital_id=hospital.id,
            resource_id=resource.id,
            ambulance_id=ambulance.id,
            quantity_allocated=2,
            reserve_resource=True,
            expected_resource_version=1,
        ),
    )
    assert allocation.status == AllocationStatus.RESERVED
    assert allocation.revalidation_version == 1
    assert resource.available_quantity == 1
    assert resource.reserved_quantity == 2
    assert emergency.status == EmergencyStatus.ALLOCATED
    assert any(getattr(o, "action", None) == "allocation.created" for o in db.added)

    # Now reject the allocation -> must release resource and reset emergency to ALLOCATING
    db.scalar.side_effect = [allocation, resource]
    updated_alloc, hospital_resp = allocation_service.record_hospital_decision(
        db,
        allocation.id,
        AllocationDecisionRequest(
            decision=HospitalResponseDecision.REJECTED,
            reason="ICU staff unavailable",
        ),
    )
    assert updated_alloc.status == AllocationStatus.REJECTED
    assert hospital_resp.decision == HospitalResponseDecision.REJECTED
    assert resource.available_quantity == 3
    assert resource.reserved_quantity == 0
    assert emergency.status == EmergencyStatus.ALLOCATING
    assert any(getattr(o, "action", None) == "allocation.rejected" for o in db.added)
    assert any(getattr(o, "action", None) == "resource.released" for o in db.added)


def test_emergency_resolved_sets_timestamp():
    db = _make_db_session()
    emergency = _make_emergency()
    db.get.return_value = emergency

    from app.schemas.emergency import EmergencyStatusUpdate

    updated = emergency_service.update_emergency_status(
        db,
        emergency.id,
        EmergencyStatusUpdate(status=EmergencyStatus.RESOLVED),
    )
    assert updated.status == EmergencyStatus.RESOLVED
    assert updated.resolved_at is not None


def test_endpoint_404_via_dependency_override():
    db = _make_db_session()
    db.get.return_value = None
    app.dependency_overrides[get_db] = lambda: (yield db)
    try:
        client = TestClient(app)
        resp = client.get(f"/api/v1/hospitals/{uuid.uuid4()}")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"
    finally:
        app.dependency_overrides.clear()
