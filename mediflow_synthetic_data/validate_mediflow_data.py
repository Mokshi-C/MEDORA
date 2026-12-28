"""Automated validation suite for MediFlow AI synthetic datasets.

Checks schema parity (SQLAlchemy models + Alembic migration), data types,
nullability, defaults, uniqueness, enums, foreign keys, resource balances,
allocation constraints, temporal consistency against scenario_metadata.json,
complete audit lifecycle coverage, staff semantics, and Member 1 mappings.
"""

from __future__ import annotations

import ast
import collections
import csv
import json
import sys
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import models  # noqa: F401
from app.database.base import Base
from app.models.enums import (
    AllocationStatus,
    AmbulanceStatus,
    AmbulanceType,
    AuditActorType,
    EmergencySeverity,
    EmergencyStatus,
    HospitalOperationalStatus,
    HospitalResponseDecision,
    PatientSex,
    ResourceType,
    UserRole,
)

BASE = Path(__file__).resolve().parent
IMPORT_DIR = BASE / "import_ready"
PROPOSED_DIR = BASE / "proposed_schema"
INTEGRATION_DIR = BASE / "integration"
VALIDATION_DIR = BASE / "validation"
MIGRATION_FILE = ROOT_DIR / "alembic" / "versions" / "5f7f9376004a_initial_mediflow_schema.py"

ACTIVE_ALLOC = {
    AllocationStatus.PENDING.value,
    AllocationStatus.RESERVED.value,
    AllocationStatus.CONFIRMED.value,
    AllocationStatus.EN_ROUTE.value,
    AllocationStatus.ARRIVED.value,
}
RESERVED_HELD = {
    AllocationStatus.RESERVED.value,
    AllocationStatus.CONFIRMED.value,
    AllocationStatus.EN_ROUTE.value,
    AllocationStatus.ARRIVED.value,
}


def load_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def is_valid_uuid(val: str) -> bool:
    try:
        uuid.UUID(val)
        return True
    except Exception:
        return False


def parse_dt(val: str) -> datetime | None:
    if not val:
        return None
    return datetime.fromisoformat(val)


def value_matches_sa_type(val: str, col_type) -> bool:
    if val == "":
        return True
    tname = col_type.__class__.__name__.upper()
    try:
        if tname == "UUID":
            uuid.UUID(val)
            return True
        if tname in {"INTEGER", "BIGINTEGER", "SMALLINTEGER"}:
            int(val)
            return True
        if tname in {"NUMERIC", "DECIMAL"}:
            d = Decimal(val)
            scale = getattr(col_type, "scale", None)
            if scale is not None:
                exp = d.as_tuple().exponent
                if isinstance(exp, int) and -exp > scale:
                    return False
            return True
        if tname == "BOOLEAN":
            return val in {"true", "false"}
        if tname == "DATETIME":
            dt = datetime.fromisoformat(val)
            return dt.tzinfo is not None if getattr(col_type, "timezone", False) else True
        if tname == "JSONB":
            json.loads(val)
            return True
        if tname in {"VARCHAR", "STRING", "ENUM"}:
            max_len = getattr(col_type, "length", None)
            if max_len is not None and len(val) > max_len:
                return False
            return True
        if tname == "TEXT":
            return True
        return True
    except Exception:
        return False


def extract_migration_columns(path: Path) -> dict[str, set[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    upgrade_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade")
    result: dict[str, set[str]] = {}
    for stmt in upgrade_fn.body:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            continue
        call = stmt.value
        if isinstance(call.func, ast.Attribute) and call.func.attr == "create_table":
            tname = ast.literal_eval(call.args[0])
            cols = {
                ast.literal_eval(arg.args[0])
                for arg in call.args[1:]
                if isinstance(arg, ast.Call)
                and isinstance(arg.func, ast.Attribute)
                and arg.func.attr == "Column"
            }
            result[tname] = cols
    return result


def main() -> None:
    VALIDATION_DIR.mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, str]] = []

    def check(name: str, passed: bool, details: str) -> None:
        checks.append({"check": name, "status": "PASS" if passed else "FAIL", "details": details})

    scenario_meta = json.loads((BASE / "scenario_metadata.json").read_text(encoding="utf-8"))
    scenario_ts = parse_dt(scenario_meta["scenario_timestamp_utc"])
    assert scenario_ts is not None

    mig_cols = extract_migration_columns(MIGRATION_FILE)

    tables_data: dict[str, list[dict[str, str]]] = {}
    table_fields: dict[str, list[str]] = {}
    schema_report_lines = [
        "# Schema Verification Report: CSV vs SQLAlchemy Models vs Initial Migration",
        "",
        f"- **Scenario timestamp:** `{scenario_meta['scenario_timestamp_utc']}` (synthetic June 2025 scenario — NOT live data)",
        f"- **Migration checked:** `alembic/versions/{MIGRATION_FILE.name}`",
        "",
        "| Table | CSV Cols | Model Cols | Migration Cols | Missing | Extra | Type Errors | Null Errors | Defaulted Not-Null Cols | Status |",
        "| --- | ---: | ---: | ---: | --- | --- | ---: | ---: | --- | :---: |",
    ]

    for tname in [
        "hospitals", "hospital_resources", "users", "patients",
        "ambulances", "emergencies", "allocations", "hospital_responses", "audit_logs",
    ]:
        fields, rows = load_csv(IMPORT_DIR / f"{tname}.csv")
        table_fields[tname] = fields
        tables_data[tname] = rows

        tbl = Base.metadata.tables[tname]
        model_col_set = {c.name for c in tbl.columns}
        mig_col_set = mig_cols.get(tname, set())
        csv_col_set = set(fields)
        missing = sorted((model_col_set | mig_col_set) - csv_col_set)
        extra = sorted(csv_col_set - (model_col_set & mig_col_set))

        type_errors = 0
        null_errors = 0
        for r in rows:
            for c in tbl.columns:
                val = r[c.name]
                if not c.nullable and val == "":
                    null_errors += 1
                elif not value_matches_sa_type(val, c.type):
                    type_errors += 1

        defaulted = [
            c.name for c in tbl.columns
            if not c.nullable and c.server_default is not None
        ]
        ok = (not missing) and (not extra) and type_errors == 0 and null_errors == 0
        schema_report_lines.append(
            f"| `{tname}` | {len(csv_col_set)} | {len(model_col_set)} | {len(mig_col_set)} | "
            f"{missing or 'none'} | {extra or 'none'} | {type_errors} | {null_errors} | "
            f"{', '.join(f'`{d}`' for d in defaulted) or 'none'} | **{'PASS' if ok else 'FAIL'}** |"
        )
        check(
            f"schema_parity:{tname}",
            ok,
            f"cols={len(csv_col_set)}, missing={missing}, extra={extra}, type_errors={type_errors}, null_errors={null_errors}",
        )

        if tname == "users":
            check(
                "security:no_password_column",
                "password" not in csv_col_set and "password_hash" not in csv_col_set,
                "Verified no password fields in users.csv",
            )

        ids = [r["id"] for r in rows]
        dup_ids = len(ids) - len(set(ids))
        bad_uuids = sum(1 for i in ids if not is_valid_uuid(i))
        check(f"pk_uuid:{tname}", dup_ids == 0 and bad_uuids == 0, f"rows={len(rows)}, dup_ids={dup_ids}, bad_uuids={bad_uuids}")

    # Unique constraints
    for tname, cols in [
        ("hospitals", ["code"]),
        ("users", ["auth_user_id"]),
        ("users", ["email"]),
        ("patients", ["external_reference"]),
        ("ambulances", ["vehicle_number"]),
        ("ambulances", ["call_sign"]),
        ("emergencies", ["case_number"]),
        ("hospital_resources", ["hospital_id", "resource_type"]),
    ]:
        keys = [tuple(r[c] for c in cols) for r in tables_data[tname] if all(r[c] != "" for c in cols)]
        dups = len(keys) - len(set(keys))
        check(f"unique:{tname}({','.join(cols)})", dups == 0, f"checked={len(keys)}, duplicates={dups}")

    # Enum checks
    for tname, col, allowed in [
        ("hospitals", "operational_status", {e.value for e in HospitalOperationalStatus}),
        ("hospital_resources", "resource_type", {e.value for e in ResourceType}),
        ("users", "role", {e.value for e in UserRole}),
        ("patients", "sex", {e.value for e in PatientSex}),
        ("ambulances", "ambulance_type", {e.value for e in AmbulanceType}),
        ("ambulances", "status", {e.value for e in AmbulanceStatus}),
        ("emergencies", "severity", {e.value for e in EmergencySeverity}),
        ("emergencies", "status", {e.value for e in EmergencyStatus}),
        ("allocations", "status", {e.value for e in AllocationStatus}),
        ("hospital_responses", "decision", {e.value for e in HospitalResponseDecision}),
        ("audit_logs", "actor_type", {e.value for e in AuditActorType}),
    ]:
        invalid = sorted({r[col] for r in tables_data[tname] if r[col] not in allowed})
        check(f"enum:{tname}.{col}", not invalid, f"invalid={invalid}")

    # Foreign key checks
    id_sets = {t: {r["id"] for r in rows} for t, rows in tables_data.items()}
    fk_rows_out = []
    for src_t, src_c, dst_t in [
        ("hospital_resources", "hospital_id", "hospitals"),
        ("users", "hospital_id", "hospitals"),
        ("ambulances", "home_hospital_id", "hospitals"),
        ("ambulances", "assigned_paramedic_id", "users"),
        ("emergencies", "patient_id", "patients"),
        ("emergencies", "reported_by_user_id", "users"),
        ("allocations", "emergency_id", "emergencies"),
        ("allocations", "hospital_id", "hospitals"),
        ("allocations", "resource_id", "hospital_resources"),
        ("allocations", "ambulance_id", "ambulances"),
        ("allocations", "created_by_user_id", "users"),
        ("hospital_responses", "allocation_id", "allocations"),
        ("hospital_responses", "hospital_id", "hospitals"),
        ("hospital_responses", "responded_by_user_id", "users"),
        ("audit_logs", "actor_user_id", "users"),
        ("audit_logs", "emergency_id", "emergencies"),
    ]:
        non_empty = [r[src_c] for r in tables_data[src_t] if r[src_c] != ""]
        orphans = sum(1 for v in non_empty if v not in id_sets[dst_t])
        fk_rows_out.append({
            "source_table": src_t,
            "source_column": src_c,
            "target_table": dst_t,
            "checked_references": str(len(non_empty)),
            "orphan_count": str(orphans),
            "status": "PASS" if orphans == 0 else "FAIL",
        })
        check(f"fk:{src_t}.{src_c}->{dst_t}", orphans == 0, f"checked={len(non_empty)}, orphans={orphans}")

    res_map = {r["id"]: r for r in tables_data["hospital_resources"]}
    alloc_map = {r["id"]: r for r in tables_data["allocations"]}
    hosp_map = {r["id"]: r for r in tables_data["hospitals"]}

    check(
        "semantic_fk:allocation_resource_belongs_to_hospital",
        sum(1 for a in tables_data["allocations"] if a["resource_id"] and res_map[a["resource_id"]]["hospital_id"] != a["hospital_id"]) == 0,
        "Verified every allocated resource belongs to its allocation hospital",
    )
    check(
        "semantic_fk:response_hospital_matches_allocation",
        sum(1 for hr in tables_data["hospital_responses"] if alloc_map[hr["allocation_id"]]["hospital_id"] != hr["hospital_id"]) == 0,
        "Verified every hospital_response hospital matches its allocation",
    )

    # Resource reservation validation
    active_reserved_by_res: dict[str, int] = collections.Counter()
    for a in tables_data["allocations"]:
        if a["resource_id"] and a["status"] in RESERVED_HELD:
            active_reserved_by_res[a["resource_id"]] += int(a["quantity_allocated"])

    res_val_rows = []
    res_failures = 0
    for r in tables_data["hospital_resources"]:
        tot, avail, resv, ver = int(r["total_quantity"]), int(r["available_quantity"]), int(r["reserved_quantity"]), int(r["version"])
        expected_resv = active_reserved_by_res.get(r["id"], 0)
        ok = tot >= 0 and avail >= 0 and resv >= 0 and (avail + resv <= tot) and ver >= 1 and resv == expected_resv
        if not ok:
            res_failures += 1
        res_val_rows.append({
            "resource_id": r["id"], "hospital_id": r["hospital_id"], "resource_type": r["resource_type"],
            "total_quantity": str(tot), "available_quantity": str(avail), "reserved_quantity": str(resv),
            "active_allocated_sum": str(expected_resv), "version": str(ver), "status": "PASS" if ok else "FAIL",
        })
    check("constraints:hospital_resources_balance_and_reservations", res_failures == 0, f"checked={len(res_val_rows)}, failures={res_failures}")

    # Allocation constraints
    active_by_em = collections.Counter(a["emergency_id"] for a in tables_data["allocations"] if a["status"] in ACTIVE_ALLOC)
    check("constraint:single_active_allocation_per_emergency", sum(1 for c in active_by_em.values() if c > 1) == 0, f"active_emergencies={len(active_by_em)}")
    check("constraint:active_allocations_only_on_accepting_hospitals", sum(1 for a in tables_data["allocations"] if a["status"] in ACTIVE_ALLOC and hosp_map[a["hospital_id"]]["is_accepting_emergencies"] != "true") == 0, "Verified accepting=true")
    check("constraint:allocation_quantity_positive", sum(1 for a in tables_data["allocations"] if int(a["quantity_allocated"]) <= 0) == 0, "Verified all quantity_allocated > 0")

    # Temporal consistency against scenario_ts
    future_ops = 0
    ttl_errors = 0
    order_errors = 0
    for tname in ["hospitals", "hospital_resources", "users", "patients", "ambulances", "emergencies", "allocations", "hospital_responses", "audit_logs"]:
        for r in tables_data[tname]:
            for col in ["created_at", "updated_at", "last_verified_at", "last_location_at", "reported_at", "resolved_at", "allocated_at", "confirmed_at", "completed_at", "responded_at"]:
                if col in r and r[col]:
                    dt = parse_dt(r[col])
                    if dt and dt > scenario_ts:
                        future_ops += 1
    for a in tables_data["allocations"]:
        al, cf, cp, ex = parse_dt(a["allocated_at"]), parse_dt(a["confirmed_at"]), parse_dt(a["completed_at"]), parse_dt(a["reservation_expires_at"])
        if not al or (cf and cf < al) or (cp and (not cf or cp < cf)):
            order_errors += 1
        if a["status"] in {AllocationStatus.PENDING.value, AllocationStatus.RESERVED.value} and (not ex or ex <= scenario_ts):
            ttl_errors += 1
        if a["status"] == AllocationStatus.EXPIRED.value and (not ex or ex > scenario_ts):
            ttl_errors += 1
    for em in tables_data["emergencies"]:
        rep, upd, res = parse_dt(em["reported_at"]), parse_dt(em["updated_at"]), parse_dt(em["resolved_at"])
        if not rep or not upd or upd < rep or (res and res < rep):
            order_errors += 1
    check("temporal:no_operational_timestamps_after_scenario", future_ops == 0, f"anchor={iso_s(scenario_ts)}, violations={future_ops}")
    check("temporal:allocation_ttl_consistency", ttl_errors == 0, f"ttl_violations={ttl_errors}")
    check("temporal:logical_event_ordering", order_errors == 0, f"ordering_errors={order_errors}")

    # Complete Audit coverage checks
    aud = tables_data["audit_logs"]
    aud_ts = [parse_dt(r["created_at"]) for r in aud]
    check("audit:chronologically_ordered", all(aud_ts[i] <= aud_ts[i + 1] for i in range(len(aud_ts) - 1)), f"entries={len(aud)}")
    check("audit:all_hospitals_registered", len({r["entity_id"] for r in aud if r["action"] == "hospital.registered"}) == len(tables_data["hospitals"]), f"expected={len(tables_data['hospitals'])}")
    check("audit:all_resources_updated", len({r["entity_id"] for r in aud if r["action"] == "resource.updated"}) == len(tables_data["hospital_resources"]), f"expected={len(tables_data['hospital_resources'])}")
    check("audit:all_emergencies_created", len({r["entity_id"] for r in aud if r["action"] == "emergency.created"}) == len(tables_data["emergencies"]), f"expected={len(tables_data['emergencies'])}")
    non_rep_ems = {e["id"] for e in tables_data["emergencies"] if e["status"] != EmergencyStatus.REPORTED.value}
    em_status_aud = {r["entity_id"] for r in aud if r["action"] == "emergency.status_updated"}
    check("audit:all_progressed_emergencies_have_status_event", non_rep_ems.issubset(em_status_aud), f"progressed={len(non_rep_ems)}, missing={len(non_rep_ems - em_status_aud)}")
    check("audit:all_allocations_created", len({r["entity_id"] for r in aud if r["action"] == "allocation.created"}) == len(tables_data["allocations"]), f"expected={len(tables_data['allocations'])}")

    rel_ems = {a["id"] for a in tables_data["allocations"] if a["status"] in {AllocationStatus.REJECTED.value, AllocationStatus.EXPIRED.value, AllocationStatus.CANCELLED.value}}
    dec_aud = {r["entity_id"] for r in aud if r["action"] in {"allocation.accepted", "allocation.conditionally_accepted", "allocation.rejected"}}
    resp_allocs = {hr["allocation_id"] for hr in tables_data["hospital_responses"]}
    check("audit:all_hospital_responses_audited", resp_allocs.issubset(dec_aud), f"responses={len(resp_allocs)}, missing={len(resp_allocs - dec_aud)}")
    rel_aud_count = sum(1 for r in aud if r["action"] == "resource.released")
    check("audit:all_released_allocations_have_release_event", rel_aud_count == len(rel_ems), f"released_events={rel_aud_count}, rejected_expired_cancelled={len(rel_ems)}")
    check("audit:append_only_no_updated_at", "updated_at" not in table_fields["audit_logs"], "Verified append-only columns")

    # Hospital staff dataset semantic & shift-window checks
    _, staff_rows = load_csv(PROPOSED_DIR / "hospital_staff.csv")
    user_hosp = {u["id"]: u["hospital_id"] for u in tables_data["users"]}
    emp_dups = len(staff_rows) - len({r["employee_code"] for r in staff_rows})
    lic_dups = len(staff_rows) - len({r["license_number"] for r in staff_rows})
    linked_uids = [r["user_id"] for r in staff_rows if r["user_id"]]
    user_dups = len(linked_uids) - len(set(linked_uids))
    bad_staff_h = sum(1 for r in staff_rows if r["hospital_uuid"] not in id_sets["hospitals"])
    bad_staff_u = sum(1 for r in staff_rows if r["user_id"] and user_hosp.get(r["user_id"]) != r["hospital_uuid"])
    bad_duty = sum(
        1 for r in staff_rows
        if (r["availability_status"] in {"available", "on_duty_busy"} and r["is_on_duty"] != "true")
        or (r["availability_status"] in {"off_shift", "on_call"} and r["is_on_duty"] != "false")
    )
    future_staff = sum(1 for r in staff_rows if parse_dt(r["last_checked_at"]) > scenario_ts)
    bad_shift_pair = 0
    bad_shift_coverage = 0
    for r in staff_rows:
        ss = parse_dt(r.get("shift_start_at", ""))
        se = parse_dt(r.get("shift_end_at", ""))
        if (ss is None) != (se is None):
            bad_shift_pair += 1
            continue
        if ss is None or se is None or ss.tzinfo is None or se.tzinfo is None or se <= ss:
            bad_shift_pair += 1
            continue
        covers = ss <= scenario_ts < se
        if r["availability_status"] in {"available", "on_duty_busy", "on_call"} and not covers:
            bad_shift_coverage += 1
        if r["availability_status"] == "off_shift" and covers:
            bad_shift_coverage += 1

    check(
        "staff:integrity_uniqueness_and_duty_consistency",
        emp_dups == 0 and lic_dups == 0 and user_dups == 0 and bad_staff_h == 0 and bad_staff_u == 0 and bad_duty == 0 and future_staff == 0,
        f"rows={len(staff_rows)}, emp_dups={emp_dups}, lic_dups={lic_dups}, user_dups={user_dups}, bad_h={bad_staff_h}, bad_u={bad_staff_u}, bad_duty={bad_duty}, future_ts={future_staff}",
    )
    check(
        "staff:shift_windows_and_readiness_coverage",
        bad_shift_pair == 0 and bad_shift_coverage == 0,
        f"rows={len(staff_rows)}, bad_shift_pairs={bad_shift_pair}, bad_coverage={bad_shift_coverage}",
    )

    # Member 1 H001-H050 mapping + unchanged historical forecast timestamps
    expected_codes = {f"H{i:03d}" for i in range(1, 51)}
    _, map_rows = load_csv(INTEGRATION_DIR / "hospital_id_mapping.csv")
    check("integration:hospital_id_mapping_H001_H050",
          {h["code"] for h in tables_data["hospitals"]} == expected_codes and {r["hospital_code"] for r in map_rows} == expected_codes and all(r["hospital_uuid"] in id_sets["hospitals"] for r in map_rows),
          f"mapped={len(map_rows)}")

    forecast_summary = {}
    for fname in ["general_beds_forecast_mapping.csv", "icu_beds_forecast_mapping.csv", "emergency_demand_forecast_mapping.csv"]:
        fcodes, bad_h, rc = set(), 0, 0
        min_t = max_t = None
        with (INTEGRATION_DIR / fname).open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rc += 1
                fcodes.add(r["hospital_code"])
                if r["hospital_uuid"] not in id_sets["hospitals"]:
                    bad_h += 1
                ot = r["forecast_origin_timestamp_utc"]
                min_t = ot if min_t is None or ot < min_t else min_t
                max_t = ot if max_t is None or ot > max_t else max_t
        forecast_summary[fname] = rc
        check(
            f"integration:{fname}",
            fcodes == expected_codes and bad_h == 0 and min_t == "2025-05-31 00:00:00+00:00" and max_t == "2025-06-29 20:00:00+00:00",
            f"rows={rc}, origin={min_t}..{max_t}, bad_uuids={bad_h}",
        )

    # Write outputs
    (VALIDATION_DIR / "schema_comparison_report.md").write_text("\n".join(schema_report_lines) + "\n", encoding="utf-8")
    with (VALIDATION_DIR / "foreign_key_validation.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(fk_rows_out[0].keys()))
        w.writeheader()
        w.writerows(fk_rows_out)
    with (VALIDATION_DIR / "resource_validation.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(res_val_rows[0].keys()))
        w.writeheader()
        w.writerows(res_val_rows)

    passed_count = sum(1 for c in checks if c["status"] == "PASS")
    failed_count = sum(1 for c in checks if c["status"] == "FAIL")

    summary = {
        **scenario_meta,
        "all_checks_passed": failed_count == 0,
        "total_checks": len(checks),
        "passed_checks": passed_count,
        "failed_checks": failed_count,
        "import_ready_counts": {k: len(v) for k, v in tables_data.items()},
        "proposed_schema_counts": {"hospital_staff": len(staff_rows)},
        "integration_counts": {"hospital_id_mapping.csv": len(map_rows), **forecast_summary},
        "audit_log_actions": dict(collections.Counter(r["action"] for r in aud)),
        "allocation_statuses": dict(collections.Counter(r["status"] for r in tables_data["allocations"])),
        "hospital_response_decisions": dict(collections.Counter(r["decision"] for r in tables_data["hospital_responses"])),
    }
    (VALIDATION_DIR / "data_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    lines = [
        "# MediFlow AI – Synthetic Dataset Validation Report",
        "",
        f"- **Dataset label:** Synthetic June 2025 operational scenario (`{scenario_meta['scenario_timestamp_utc']}`) — **NOT live hospital data**",
        f"- **Overall result:** {'ALL CHECKS PASSED' if failed_count == 0 else f'FAILED ({failed_count} check(s))'}",
        f"- **Checks run:** {len(checks)} (`{passed_count}` PASS, `{failed_count}` FAIL)",
        f"- **Random seed:** `{scenario_meta['seed']}` (deterministic / reproducible)",
        "- **Database modified:** No (CSV generation & offline validation only)",
        "",
        "## Check Results",
        "",
        "| Check | Status | Details |",
        "| --- | :---: | --- |",
    ]
    for c in checks:
        lines.append(f"| `{c['check']}` | **{c['status']}** | {c['details']} |")
    (VALIDATION_DIR / "validation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"VALIDATION COMPLETE: {passed_count}/{len(checks)} PASS, {failed_count} FAIL")
    if failed_count > 0:
        for c in checks:
            if c["status"] == "FAIL":
                print("FAIL:", c)
        sys.exit(1)


def iso_s(dt: datetime) -> str:
    return dt.isoformat()


if __name__ == "__main__":
    main()
