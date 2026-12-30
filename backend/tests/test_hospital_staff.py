"""Offline tests for HospitalStaff model, readiness semantics, and migration DDL.

Does NOT connect to Supabase or execute any database migrations.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers

from app import models  # noqa: F401
from app.database.base import Base
from app.models.ambulance import Ambulance
from app.models.enums import (
    ShiftType,
    StaffAvailabilityStatus,
    StaffRole,
    UserRole,
)
from app.models.hospital import Hospital
from app.models.hospital_staff import HospitalStaff
from app.models.user import User
from app.services.staff_readiness import (
    build_ready_staff_query,
    evaluate_staff_readiness,
    is_shift_covering,
    validate_duty_combination,
    validate_shift_window,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_FILE = (
    REPO_ROOT / "alembic" / "versions" / "8c2d9a41e7f0_add_hospital_staff_table.py"
)


def _utc(hour: int, minute: int = 0, day: int = 30) -> datetime:
    return datetime(2025, 6, day, hour, minute, tzinfo=timezone.utc)


def _make_staff(**overrides) -> HospitalStaff:
    defaults = dict(
        id=uuid.uuid4(),
        employee_code="STF-H001-0001",
        hospital_id=uuid.uuid4(),
        full_name="Dr. Asha Rao",
        staff_role=StaffRole.EMERGENCY_PHYSICIAN,
        department_specialty="Emergency Medicine",
        shift=ShiftType.MORNING,
        shift_start_at=_utc(6),
        shift_end_at=_utc(14),
        availability_status=StaffAvailabilityStatus.AVAILABLE,
        is_on_duty=True,
    )
    defaults.update(overrides)
    return HospitalStaff(**defaults)


def test_staff_model_creation_and_relationships():
    configure_mappers()

    hospital = Hospital(
        id=uuid.uuid4(),
        name="Test Hospital",
        code="H999",
        address="1 Test Rd",
        city="Bengaluru",
        state="KA",
        latitude=12.97,
        longitude=77.59,
    )
    user = User(
        id=uuid.uuid4(),
        auth_user_id=uuid.uuid4(),
        email="doc@mediflow-demo.local",
        full_name="Dr. Asha Rao",
        role=UserRole.DOCTOR,
        hospital_id=hospital.id,
    )
    staff = _make_staff(hospital_id=hospital.id, user_id=user.id)
    staff.hospital = hospital
    staff.user = user

    assert staff in hospital.staff_members
    assert user.staff_profile is staff
    assert staff.hospital is hospital
    assert staff.user is user

    # Confirm existing ambulances.assigned_paramedic_id still references users.id
    amb_fk = next(iter(Ambulance.__table__.c.assigned_paramedic_id.foreign_keys))
    assert amb_fk.target_fullname == "users.id"


def test_duty_combination_validation():
    assert validate_duty_combination(StaffAvailabilityStatus.AVAILABLE, True) is True
    assert validate_duty_combination(StaffAvailabilityStatus.ON_DUTY_BUSY, True) is True
    assert validate_duty_combination(StaffAvailabilityStatus.ON_CALL, False) is True
    assert validate_duty_combination(StaffAvailabilityStatus.OFF_SHIFT, False) is True

    # Invalid combinations
    assert validate_duty_combination(StaffAvailabilityStatus.AVAILABLE, False) is False
    assert validate_duty_combination(StaffAvailabilityStatus.ON_DUTY_BUSY, False) is False
    assert validate_duty_combination(StaffAvailabilityStatus.ON_CALL, True) is False
    assert validate_duty_combination(StaffAvailabilityStatus.OFF_SHIFT, True) is False


def test_shift_window_validation():
    assert validate_shift_window(None, None) is True
    assert validate_shift_window(_utc(6), _utc(14)) is True
    # Overnight window is valid when date advances
    assert validate_shift_window(_utc(22), _utc(6, day=1) + timedelta(days=30)) is True

    # Invalid pairs
    assert validate_shift_window(_utc(6), None) is False
    assert validate_shift_window(None, _utc(14)) is False
    assert validate_shift_window(_utc(14), _utc(14)) is False
    assert validate_shift_window(_utc(22), _utc(6)) is False


def test_half_open_shift_coverage_at_emergency_reported_at():
    staff = _make_staff(shift_start_at=_utc(6), shift_end_at=_utc(14))

    assert is_shift_covering(staff, _utc(5, 59)) is False
    assert is_shift_covering(staff, _utc(6, 0)) is True   # start inclusive
    assert is_shift_covering(staff, _utc(10, 30)) is True
    assert is_shift_covering(staff, _utc(13, 59)) is True
    assert is_shift_covering(staff, _utc(14, 0)) is False  # end exclusive


def test_readiness_tiers_and_on_call_not_excluded():
    reported_at = _utc(8)

    avail = _make_staff(availability_status=StaffAvailabilityStatus.AVAILABLE, is_on_duty=True)
    busy = _make_staff(availability_status=StaffAvailabilityStatus.ON_DUTY_BUSY, is_on_duty=True)
    on_call = _make_staff(availability_status=StaffAvailabilityStatus.ON_CALL, is_on_duty=False)
    on_call_flex = _make_staff(
        availability_status=StaffAvailabilityStatus.ON_CALL,
        is_on_duty=False,
        shift_start_at=None,
        shift_end_at=None,
    )
    off_shift = _make_staff(
        availability_status=StaffAvailabilityStatus.OFF_SHIFT,
        is_on_duty=False,
        shift_start_at=_utc(14),
        shift_end_at=_utc(22),
    )

    r_avail = evaluate_staff_readiness(avail, reported_at)
    r_busy = evaluate_staff_readiness(busy, reported_at)
    r_on_call = evaluate_staff_readiness(on_call, reported_at)
    r_flex = evaluate_staff_readiness(on_call_flex, reported_at)
    r_off = evaluate_staff_readiness(off_shift, reported_at)

    assert (r_avail.tier, r_avail.weight, r_avail.covers_emergency_time) == ("immediate", 1.0, True)
    assert (r_busy.tier, r_busy.weight, r_busy.covers_emergency_time) == ("reduced", 0.35, True)
    assert (r_on_call.tier, r_on_call.weight, r_on_call.covers_emergency_time) == ("conditional", 0.6, True)
    assert (r_flex.tier, r_flex.weight) == ("conditional", 0.6)
    assert (r_off.tier, r_off.weight, r_off.covers_emergency_time) == ("unavailable", 0.0, False)

    # Available staff outside shift window scores 0.0
    r_outside = evaluate_staff_readiness(avail, _utc(14, 0))
    assert r_outside.covers_emergency_time is False
    assert r_outside.weight == 0.0

    # Verify compiled SQL does NOT exclude on_call via blanket is_on_duty = true
    stmt = build_ready_staff_query(
        avail.hospital_id,
        reported_at,
        roles=[StaffRole.EMERGENCY_PHYSICIAN],
        include_on_call=True,
        include_on_duty_busy=True,
    )
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "on_call" in sql or "availability_status =" in sql
    assert "shift_start_at <=" in sql
    assert "shift_end_at >" in sql or "< hospital_staff.shift_end_at" in sql
    assert "OR " in sql


def test_migration_metadata_consistency_and_no_redundant_indexes():
    source = MIGRATION_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    # Verify chained dependency on initial migration 5f7f9376004a
    down_rev = None
    for node in tree.body:
        target_name = None
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value = node.value
        if target_name == "down_revision":
            down_rev = ast.literal_eval(value)
    assert down_rev == "5f7f9376004a"

    upgrade_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade")
    mig_cols: set[str] = set()
    mig_uqs: set[str] = set()
    mig_fks: set[str] = set()
    mig_cks: set[str] = set()
    mig_ixs: set[str] = set()

    for stmt in upgrade_fn.body:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            continue
        call = stmt.value
        if not isinstance(call.func, ast.Attribute):
            continue
        if call.func.attr == "create_table":
            for arg in call.args[1:]:
                if not isinstance(arg, ast.Call) or not isinstance(arg.func, ast.Attribute):
                    continue
                kind = arg.func.attr
                if kind == "Column":
                    mig_cols.add(ast.literal_eval(arg.args[0]))
                    if (
                        len(arg.args) > 1
                        and isinstance(arg.args[1], ast.Call)
                        and getattr(arg.args[1].func, "attr", "") == "Enum"
                    ):
                        for kw in arg.args[1].keywords:
                            if kw.arg == "name":
                                mig_cks.add(f"ck_hospital_staff_{ast.literal_eval(kw.value)}")
                elif kind == "UniqueConstraint":
                    for kw in arg.keywords:
                        if kw.arg == "name":
                            mig_uqs.add(ast.literal_eval(kw.value.args[0]))
                elif kind == "ForeignKeyConstraint":
                    for kw in arg.keywords:
                        if kw.arg == "name":
                            mig_fks.add(ast.literal_eval(kw.value.args[0]))
                elif kind == "CheckConstraint":
                    for kw in arg.keywords:
                        if kw.arg == "name":
                            mig_cks.add(ast.literal_eval(kw.value.args[0]))
        elif call.func.attr == "create_index":
            name_node = call.args[0]
            mig_ixs.add(
                ast.literal_eval(name_node.args[0])
                if isinstance(name_node, ast.Call)
                else ast.literal_eval(name_node)
            )

    tbl = Base.metadata.tables["hospital_staff"]
    assert mig_cols == {c.name for c in tbl.columns}
    assert mig_uqs == {c.name for c in tbl.constraints if c.__class__.__name__ == "UniqueConstraint"}
    assert mig_fks == {fk.name for fk in tbl.foreign_key_constraints}
    assert mig_cks == {c.name for c in tbl.constraints if c.__class__.__name__ == "CheckConstraint"}
    assert mig_ixs == {ix.name for ix in tbl.indexes}

    # Confirm removed redundant single-column indexes stay absent
    assert "ix_hospital_staff_hospital_id" not in mig_ixs
    assert "ix_hospital_staff_department_specialty" not in mig_ixs
    assert "ix_hospital_staff_employee_code" not in mig_ixs
    assert "ix_hospital_staff_user_id" not in mig_ixs


def test_offline_alembic_ddl_compilation():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            "../alembic.ini",
            "upgrade",
            "head",
            "--sql",
        ],
        cwd=str(REPO_ROOT / "backend"),
        capture_output=True,
        text=True,
        check=True,
    )
    sql = result.stdout
    assert "Running upgrade 5f7f9376004a -> 8c2d9a41e7f0" in sql
    assert "CREATE TABLE hospital_staff" in sql
    assert "shift_start_at TIMESTAMP WITH TIME ZONE" in sql
    assert "shift_end_at TIMESTAMP WITH TIME ZONE" in sql
    assert "ck_hospital_staff_duty_consistency" in sql
    assert "ck_hospital_staff_shift_window" in sql
    assert "uq_hospital_staff_user_id" in sql
    assert "WHERE shift_start_at IS NOT NULL AND shift_end_at IS NOT NULL" in sql
