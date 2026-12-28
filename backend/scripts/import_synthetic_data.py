"""Safe, transactional synthetic dataset importer for MediFlow AI (DEV/STAGING ONLY).

Safety guarantees:
  - Defaults to DRY-RUN mode (no database writes unless --execute is passed).
  - Never deletes, truncates, drops, or overwrites existing records.
  - Aborts immediately if ANY target table already contains rows.
  - Requires --allow-synthetic-users when importing synthetic users.csv into public.users
    (never touches Supabase auth.users; synthetic @mediflow-demo.local profiles cannot sign in).
  - Runs all inserts inside a SINGLE SQLAlchemy transaction and rolls back on ANY error.
  - Verifies row counts, foreign keys, resource balances/reservations, allocation invariants,
    and staff duty/shift constraints BEFORE committing.
  - Uses existing app.database.session (engine / SessionLocal) without modifying .env or migrations.
  - Writes a detailed JSON + Markdown report after every run.

Usage (from MediFlow/backend):
  # 1. Offline dry-run (reads ZIP, validates all transforms/enums/FKs; zero DB writes)
  .\venv\Scripts\python.exe scripts\import_synthetic_data.py --dry-run --offline

  # 2. Live dry-run (checks alembic_version & empty tables read-only; zero DB writes)
  .\venv\Scripts\python.exe scripts\import_synthetic_data.py --dry-run

  # 3. Actual import (ONLY after explicit approval, DEV/STAGING ONLY)
  .\venv\Scripts\python.exe scripts\import_synthetic_data.py --execute --allow-synthetic-users
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import json
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app import models  # noqa: F401
from app.database.base import Base
from app.models.allocation import Allocation, HospitalResponse
from app.models.ambulance import Ambulance
from app.models.audit_log import AuditLog
from app.models.emergency import Emergency
from app.models.hospital import Hospital, HospitalResource
from app.models.hospital_staff import HospitalStaff
from app.models.patient import Patient
from app.models.user import User

REQUIRED_ALEMBIC_REVISION = "8c2d9a41e7f0"
DEFAULT_ZIP_PATH = REPO_ROOT / "mediflow_synthetic_data.zip"
DEFAULT_REPORT_DIR = Path(__file__).resolve().parent / "reports"
SYNTHETIC_EMAIL_DOMAIN = "@mediflow-demo.local"
BATCH_SIZE = 500
MAX_PARAMS_PER_BATCH = 20_000
TX_LOCK_TIMEOUT = "15s"
TX_STATEMENT_TIMEOUT = "60s"
TX_IDLE_IN_TX_TIMEOUT = "60s"


@dataclass(frozen=True)
class ImportSpec:
    table_name: str
    model: type[Base]
    zip_member: str
    transform: str = "identity"


# Strict FK topological import order matching Base.metadata.sorted_tables.
IMPORT_PLAN: list[ImportSpec] = [
    ImportSpec("hospitals", Hospital, "mediflow_synthetic_data/import_ready/hospitals.csv"),
    ImportSpec("patients", Patient, "mediflow_synthetic_data/import_ready/patients.csv"),
    ImportSpec(
        "hospital_resources",
        HospitalResource,
        "mediflow_synthetic_data/import_ready/hospital_resources.csv",
    ),
    ImportSpec("users", User, "mediflow_synthetic_data/import_ready/users.csv"),
    ImportSpec("ambulances", Ambulance, "mediflow_synthetic_data/import_ready/ambulances.csv"),
    ImportSpec("emergencies", Emergency, "mediflow_synthetic_data/import_ready/emergencies.csv"),
    ImportSpec(
        "hospital_staff",
        HospitalStaff,
        "mediflow_synthetic_data/proposed_schema/hospital_staff.csv",
        transform="hospital_staff",
    ),
    ImportSpec("allocations", Allocation, "mediflow_synthetic_data/import_ready/allocations.csv"),
    ImportSpec("audit_logs", AuditLog, "mediflow_synthetic_data/import_ready/audit_logs.csv"),
    ImportSpec(
        "hospital_responses",
        HospitalResponse,
        "mediflow_synthetic_data/import_ready/hospital_responses.csv",
    ),
]


def _convert_value(col: sa.Column[Any], raw: str) -> Any:
    """Convert a CSV string cell into the exact Python type expected by SQLAlchemy."""
    if raw == "":
        if not col.nullable:
            raise ValueError(f"Empty value for NOT NULL column {col.table.name}.{col.name}")
        return None

    ctype = col.type
    if isinstance(ctype, sa.Enum):
        enum_cls = ctype.enum_class
        if enum_cls is None:
            if raw not in ctype.enums:
                raise ValueError(f"Invalid enum value '{raw}' for {col.table.name}.{col.name}")
            return raw
        return enum_cls(raw)

    type_name = ctype.__class__.__name__.upper()
    if type_name == "UUID":
        return uuid.UUID(raw)
    if type_name in {"INTEGER", "BIGINTEGER", "SMALLINTEGER"}:
        return int(raw)
    if type_name in {"NUMERIC", "DECIMAL"}:
        return Decimal(raw)
    if type_name == "BOOLEAN":
        lowered = raw.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        raise ValueError(f"Invalid boolean '{raw}' for {col.table.name}.{col.name}")
    if type_name == "DATETIME":
        dt = datetime.fromisoformat(raw)
        if getattr(ctype, "timezone", False) and dt.tzinfo is None:
            raise ValueError(f"Naive timestamp '{raw}' for tz-aware {col.table.name}.{col.name}")
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt
    if type_name == "JSONB":
        return json.loads(raw)
    if type_name in {"VARCHAR", "STRING"}:
        max_len = getattr(ctype, "length", None)
        if max_len is not None and len(raw) > max_len:
            raise ValueError(
                f"Length {len(raw)} exceeds max {max_len} for {col.table.name}.{col.name}"
            )
        return raw
    return raw


def _read_and_transform(spec: ImportSpec, zf: zipfile.ZipFile) -> list[dict[str, Any]]:
    """Read a CSV from the verified ZIP archive, transform schema, and coerce types."""
    table = spec.model.__table__
    expected_cols = {c.name for c in table.columns}

    with zf.open(spec.zip_member) as fh:
        reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8"))
        raw_headers = set(reader.fieldnames or [])
        if spec.transform == "hospital_staff":
            if "hospital_code" not in raw_headers or "hospital_uuid" not in raw_headers:
                raise ValueError(
                    "hospital_staff.csv missing expected helper columns hospital_code/hospital_uuid"
                )
            mapped_headers = (raw_headers - {"hospital_code", "hospital_uuid"}) | {"hospital_id"}
        else:
            mapped_headers = raw_headers

        missing = sorted(expected_cols - mapped_headers)
        extra = sorted(mapped_headers - expected_cols)
        if missing or extra:
            raise ValueError(
                f"Schema mismatch for {spec.table_name}: missing={missing}, extra={extra}"
            )

        converted_rows: list[dict[str, Any]] = []
        for row_num, raw_row in enumerate(reader, start=2):
            if spec.transform == "hospital_staff":
                raw_row = dict(raw_row)
                raw_row.pop("hospital_code", None)
                raw_row["hospital_id"] = raw_row.pop("hospital_uuid")

            coerced: dict[str, Any] = {}
            for col in table.columns:
                try:
                    coerced[col.name] = _convert_value(col, raw_row[col.name])
                except Exception as exc:
                    raise ValueError(
                        f"{spec.zip_member} line {row_num}, column '{col.name}': {exc}"
                    ) from exc
            converted_rows.append(coerced)

    return converted_rows


def _validate_in_memory(datasets: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Validate PKs, FKs, synthetic Auth safety, resources, allocations, and staff BEFORE DB writes."""
    id_sets = {t: {r["id"] for r in rows} for t, rows in datasets.items()}
    for t, rows in datasets.items():
        if len(id_sets[t]) != len(rows):
            raise ValueError(f"Duplicate primary key UUID detected in {t}")

    # Synthetic Supabase Auth separation guard
    bad_emails = [
        r["email"]
        for r in datasets["users"]
        if not str(r["email"]).endswith(SYNTHETIC_EMAIL_DOMAIN)
    ]
    if bad_emails:
        raise ValueError(
            f"Refusing non-synthetic email(s) in users.csv (expected {SYNTHETIC_EMAIL_DOMAIN}): {bad_emails[:5]}"
        )

    # FK checks across all loaded tables
    fk_checked = 0
    for spec in IMPORT_PLAN:
        tbl = spec.model.__table__
        for fk in tbl.foreign_key_constraints:
            src_col = fk.column_keys[0]
            dst_table = fk.elements[0].column.table.name
            for r in datasets[spec.table_name]:
                val = r[src_col]
                if val is not None:
                    fk_checked += 1
                    if val not in id_sets[dst_table]:
                        raise ValueError(
                            f"Orphan FK in {spec.table_name}.{src_col} -> {dst_table}.id: {val}"
                        )

    # Resource reservation consistency
    active_held = {"reserved", "confirmed", "en_route", "arrived"}
    held_sum: dict[uuid.UUID, int] = collections.Counter()
    for a in datasets["allocations"]:
        if a["resource_id"] is not None and a["status"].value in active_held:
            held_sum[a["resource_id"]] += a["quantity_allocated"]

    for res in datasets["hospital_resources"]:
        tot = res["total_quantity"]
        avail = res["available_quantity"]
        resv = res["reserved_quantity"]
        if tot < 0 or avail < 0 or resv < 0 or avail + resv > tot:
            raise ValueError(f"Invalid resource quantities on {res['id']}")
        if resv != held_sum.get(res["id"], 0):
            raise ValueError(
                f"Reserved mismatch on {res['id']}: csv={resv}, allocations={held_sum.get(res['id'], 0)}"
            )

    # Staff duty & shift window consistency
    seen_staff_users: set[uuid.UUID] = set()
    for s in datasets["hospital_staff"]:
        avail = s["availability_status"].value
        duty = s["is_on_duty"]
        if not ((avail in {"available", "on_duty_busy"} and duty) or (avail in {"on_call", "off_shift"} and not duty)):
            raise ValueError(f"Duty inconsistency on hospital_staff {s['employee_code']}")
        ss, se = s["shift_start_at"], s["shift_end_at"]
        if (ss is None) != (se is None) or (ss is not None and se <= ss):
            raise ValueError(f"Invalid shift window on hospital_staff {s['employee_code']}")
        if s["user_id"] is not None:
            if s["user_id"] in seen_staff_users:
                raise ValueError(f"Duplicate hospital_staff.user_id: {s['user_id']}")
            seen_staff_users.add(s["user_id"])

    # Active allocation uniqueness per emergency
    active_alloc = {"pending", "reserved", "confirmed", "en_route", "arrived"}
    seen_active_em: set[uuid.UUID] = set()
    for a in datasets["allocations"]:
        if a["status"].value in active_alloc:
            if a["emergency_id"] in seen_active_em:
                raise ValueError(f"Multiple active allocations for emergency {a['emergency_id']}")
            seen_active_em.add(a["emergency_id"])

    return {
        "row_counts": {k: len(v) for k, v in datasets.items()},
        "total_rows": sum(len(v) for v in datasets.values()),
        "fk_references_verified": fk_checked,
        "synthetic_auth_users_count": len(datasets["users"]),
        "synthetic_email_domain": SYNTHETIC_EMAIL_DOMAIN,
    }


def _calculate_batch_size(num_columns: int, *, max_rows: int = BATCH_SIZE) -> int:
    """Return max safe rows per multi-row INSERT keeping bound params strictly < 20,000."""
    if num_columns <= 0:
        raise ValueError(f"num_columns must be positive, got {num_columns}")
    param_limited = (MAX_PARAMS_PER_BATCH - 1) // num_columns
    if param_limited < 1:
        raise ValueError(
            f"Table has {num_columns} columns, exceeding MAX_PARAMS_PER_BATCH={MAX_PARAMS_PER_BATCH}"
        )
    return min(max_rows, param_limited)


def _lock_target_tables(session: Session) -> None:
    """Acquire SHARE ROW EXCLUSIVE locks on all 10 target tables in one statement.

    Acquiring all locks together inside the write transaction eliminates the
    check-then-insert race condition and prevents lock-order deadlocks.
    """
    qualified = ", ".join(f"public.{spec.table_name}" for spec in IMPORT_PLAN)
    session.execute(text(f"LOCK TABLE {qualified} IN SHARE ROW EXCLUSIVE MODE"))


def _apply_transaction_timeouts(session: Session) -> dict[str, str]:
    """Apply transaction-local PostgreSQL timeouts (automatically reset on commit/rollback)."""
    settings = {
        "lock_timeout": TX_LOCK_TIMEOUT,
        "statement_timeout": TX_STATEMENT_TIMEOUT,
        "idle_in_transaction_session_timeout": TX_IDLE_IN_TX_TIMEOUT,
    }
    for param, value in settings.items():
        session.execute(text(f"SET LOCAL {param} = '{value}'"))
    return settings


def _check_database_preflight(
    session: Session,
    *,
    acquire_locks: bool,
) -> dict[str, Any]:
    """Verify Alembic head revision and confirm ALL target tables are empty.

    Runs on the caller's active SQLAlchemy Session transaction. When
    acquire_locks=True (live --execute mode), locks all target tables with
    SHARE ROW EXCLUSIVE MODE and applies transaction-local timeouts before
    verifying revision and row counts.
    """
    tx_timeouts: dict[str, str] = {}
    if acquire_locks:
        _lock_target_tables(session)
        tx_timeouts = _apply_transaction_timeouts(session)

    revs = (
        session.execute(text("SELECT version_num FROM public.alembic_version"))
        .scalars()
        .all()
    )
    if revs != [REQUIRED_ALEMBIC_REVISION]:
        raise RuntimeError(
            f"Unexpected Alembic revision {revs}; expected ['{REQUIRED_ALEMBIC_REVISION}']."
        )

    insp = inspect(session.connection())
    existing_tables = set(insp.get_table_names(schema="public"))
    pre_counts: dict[str, int] = {}
    non_empty: dict[str, int] = {}

    for spec in IMPORT_PLAN:
        if spec.table_name not in existing_tables:
            raise RuntimeError(f"Missing required table public.{spec.table_name}")
        cnt = int(
            session.execute(text(f"SELECT COUNT(*) FROM public.{spec.table_name}")).scalar_one()
        )
        pre_counts[spec.table_name] = cnt
        if cnt > 0:
            non_empty[spec.table_name] = cnt

    if non_empty:
        raise RuntimeError(
            "Aborting import to prevent duplicates/overwrites: non-empty table(s) found: "
            f"{non_empty}"
        )

    return {
        "alembic_revision": revs[0],
        "locks_acquired": acquire_locks,
        "lock_mode": "SHARE ROW EXCLUSIVE" if acquire_locks else None,
        "locked_tables": [spec.table_name for spec in IMPORT_PLAN] if acquire_locks else [],
        "transaction_timeouts": tx_timeouts,
        "pre_import_counts": pre_counts,
    }


def _verify_post_insert_in_tx(session: Session, expected_counts: dict[str, int]) -> dict[str, Any]:
    """Run live SQL integrity checks INSIDE the active transaction before commit."""
    db_counts: dict[str, int] = {}
    for spec in IMPORT_PLAN:
        actual = int(
            session.execute(text(f"SELECT COUNT(*) FROM public.{spec.table_name}")).scalar_one()
        )
        db_counts[spec.table_name] = actual
        if actual != expected_counts[spec.table_name]:
            raise RuntimeError(
                f"Count mismatch on {spec.table_name}: expected={expected_counts[spec.table_name]}, actual={actual}"
            )

    # Resource reservation parity query inside PostgreSQL
    res_mismatch = int(
        session.execute(
            text(
                """
                WITH active_res AS (
                    SELECT resource_id, COALESCE(SUM(quantity_allocated), 0) AS held
                    FROM public.allocations
                    WHERE resource_id IS NOT NULL
                      AND status IN ('reserved', 'confirmed', 'en_route', 'arrived')
                    GROUP BY resource_id
                )
                SELECT COUNT(*)
                FROM public.hospital_resources hr
                LEFT JOIN active_res ar ON ar.resource_id = hr.id
                WHERE hr.reserved_quantity != COALESCE(ar.held, 0)
                   OR hr.total_quantity < 0
                   OR hr.available_quantity < 0
                   OR hr.reserved_quantity < 0
                   OR hr.available_quantity + hr.reserved_quantity > hr.total_quantity
                """
            )
        ).scalar_one()
    )
    if res_mismatch != 0:
        raise RuntimeError(f"Post-insert resource consistency failures: {res_mismatch}")

    # Verify allocation -> resource belongs to same hospital
    cross_hosp_mismatch = int(
        session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM public.allocations a
                JOIN public.hospital_resources hr ON hr.id = a.resource_id
                WHERE a.hospital_id != hr.hospital_id
                """
            )
        ).scalar_one()
    )
    if cross_hosp_mismatch != 0:
        raise RuntimeError(
            f"Post-insert allocation/resource hospital mismatches: {cross_hosp_mismatch}"
        )

    return {
        "db_counts": db_counts,
        "resource_consistency_failures": res_mismatch,
        "cross_hospital_resource_mismatches": cross_hosp_mismatch,
    }


def _write_report(report: dict[str, Any], report_dir: Path) -> tuple[Path, Path]:
    report_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = report_dir / f"import_report_{ts}.json"
    md_path = report_dir / f"import_report_{ts}.md"

    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    lines = [
        "# MediFlow AI – Synthetic Dataset Import Report",
        "",
        f"- **Mode:** `{report['mode']}`",
        f"- **Status:** **{report['status']}**",
        f"- **Timestamp (UTC):** `{report['executed_at_utc']}`",
        f"- **Source ZIP:** `{report['zip_path']}`",
        f"- **Alembic revision:** `{report.get('db_preflight', {}).get('alembic_revision', 'offline')}`",
        f"- **Total rows:** `{report.get('validation', {}).get('total_rows', 0)}`",
        f"- **Supabase `auth.users` touched:** `No` (synthetic profiles remain isolated in `public.users`)",
        "",
        "## Per-Table Row Counts",
        "",
        "| Order | Table | CSV Rows | Verified DB Rows |",
        "| :---: | --- | ---: | ---: |",
    ]
    counts = report.get("validation", {}).get("row_counts", {})
    db_counts = report.get("post_verify", {}).get("db_counts", {})
    for idx, spec in enumerate(IMPORT_PLAN, start=1):
        lines.append(
            f"| {idx} | `{spec.table_name}` | {counts.get(spec.table_name, '-')} | {db_counts.get(spec.table_name, '-')} |"
        )
    if report.get("error"):
        lines.extend(["", "## Error", "", f"```text\n{report['error']}\n```"])
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Safe MediFlow synthetic dataset importer.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Validate only (default).")
    mode.add_argument("--execute", action="store_true", help="Actually execute transactional import.")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="With --dry-run, skip connecting to Supabase entirely.",
    )
    parser.add_argument(
        "--allow-synthetic-users",
        action="store_true",
        help="Explicitly confirm importing synthetic @mediflow-demo.local profiles into public.users (DEV/STAGING ONLY).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Display per-table and per-batch progress logs with elapsed timing.",
    )
    parser.add_argument("--zip-path", type=Path, default=DEFAULT_ZIP_PATH)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    execute = bool(args.execute)
    report: dict[str, Any] = {
        "mode": "execute" if execute else ("dry_run_offline" if args.offline else "dry_run_live"),
        "status": "STARTED",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "zip_path": str(args.zip_path.resolve()),
        "supabase_auth_touched": False,
    }

    try:
        if execute and not args.allow_synthetic_users:
            raise RuntimeError(
                "Refusing live import without --allow-synthetic-users. "
                "Verify you are targeting a DEV/STAGING Supabase project (never production)."
            )
        if not args.zip_path.exists():
            raise FileNotFoundError(f"ZIP archive not found: {args.zip_path}")

        with zipfile.ZipFile(args.zip_path, "r") as zf:
            bad_crc = zf.testzip()
            if bad_crc is not None:
                raise RuntimeError(f"ZIP CRC check failed on {bad_crc}")
            datasets = {spec.table_name: _read_and_transform(spec, zf) for spec in IMPORT_PLAN}

        report["validation"] = _validate_in_memory(datasets)

        if args.offline and not execute:
            report["status"] = "DRY_RUN_OFFLINE_PASS"
            json_path, md_path = _write_report(report, args.report_dir)
            print(f"DRY-RUN (offline) PASSED: {report['validation']['total_rows']} rows validated.")
            print(f"Report written: {md_path}")
            return

        # Lazy import so --dry-run --offline never initializes SSL/engine.
        from app.database.session import SessionLocal

        if not execute:
            # Live read-only dry-run runs inside one transaction and always rolls back.
            with SessionLocal() as session:
                try:
                    report["db_preflight"] = _check_database_preflight(
                        session, acquire_locks=False
                    )
                finally:
                    session.rollback()
            report["status"] = "DRY_RUN_LIVE_PASS"
            json_path, md_path = _write_report(report, args.report_dir)
            print(
                f"DRY-RUN (live read-only) PASSED: target DB is at {REQUIRED_ALEMBIC_REVISION} "
                "and all 10 tables are empty."
            )
            print(f"Report written: {md_path}")
            return

        # Single atomic transaction:
        #   LOCK TABLE (all 10, SHARE ROW EXCLUSIVE) -> SET LOCAL timeouts ->
        #   verify alembic_version -> verify empty tables -> multi-row INSERT
        #   all 5,435 rows -> post-insert checks -> commit.
        import_started = time.perf_counter()
        batch_plan: dict[str, dict[str, int]] = {}
        with SessionLocal() as session:
            try:
                report["db_preflight"] = _check_database_preflight(
                    session, acquire_locks=True
                )
                total_tables = len(IMPORT_PLAN)
                for tbl_idx, spec in enumerate(IMPORT_PLAN, start=1):
                    rows = datasets[spec.table_name]
                    num_cols = len(spec.model.__table__.columns)
                    batch_size = _calculate_batch_size(num_cols)
                    total_rows_tbl = len(rows)
                    table_started = time.perf_counter()
                    inserted = 0
                    batches = 0

                    for offset in range(0, total_rows_tbl, batch_size):
                        batch = rows[offset : offset + batch_size]
                        batches += 1
                        session.execute(
                            sa.insert(spec.model.__table__).values(batch)
                        )
                        inserted += len(batch)
                        if args.verbose and total_rows_tbl > batch_size:
                            elapsed_batch = time.perf_counter() - table_started
                            print(
                                f"  [{tbl_idx}/{total_tables}] {spec.table_name} "
                                f"batch {batches}: {inserted}/{total_rows_tbl} rows "
                                f"({elapsed_batch:.2f}s)"
                            )

                    table_elapsed = time.perf_counter() - table_started
                    batch_plan[spec.table_name] = {
                        "columns": num_cols,
                        "batch_size": batch_size,
                        "batches": batches,
                        "max_bound_params": min(total_rows_tbl, batch_size) * num_cols,
                    }
                    if args.verbose:
                        batch_label = "batch" if batches == 1 else "batches"
                        print(
                            f"[{tbl_idx}/{total_tables}] {spec.table_name}: "
                            f"{inserted}/{total_rows_tbl} rows "
                            f"({batches} {batch_label}, {table_elapsed:.2f}s)"
                        )

                report["batch_plan"] = batch_plan
                report["post_verify"] = _verify_post_insert_in_tx(
                    session, report["validation"]["row_counts"]
                )
                session.commit()
                total_elapsed = time.perf_counter() - import_started
                report["total_elapsed_seconds"] = round(total_elapsed, 3)
                report["status"] = "IMPORT_COMMITTED_PASS"
            except Exception:
                session.rollback()
                report["status"] = "ROLLED_BACK_FAILED"
                raise

        json_path, md_path = _write_report(report, args.report_dir)
        print(
            f"IMPORT COMMITTED: {report['validation']['total_rows']} rows across "
            f"{len(IMPORT_PLAN)} tables in {report['total_elapsed_seconds']:.2f}s."
        )
        print(f"Report written: {md_path}")

    except Exception as exc:
        if report["status"] == "STARTED":
            report["status"] = "FAILED"
        report["error"] = f"{exc.__class__.__name__}: {exc}"
        json_path, md_path = _write_report(report, args.report_dir)
        print(f"FAILED ({report['status']}): {report['error']}")
        print(f"Report written: {md_path}")
        sys.exit(1)


if __name__ == "__main__":
    main()
