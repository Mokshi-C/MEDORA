"""PostgreSQL persistence repository for AI Engine executions, forecasts, and replanning.

Reuses Member 2's Supabase PostgreSQL SQLAlchemy engine configuration
(``postgresql+pg8000`` + ``backend/certificates/prod-ca-2021.crt``) without
exposing credentials or modifying any existing Member 2 tables.

Safety invariants:
  - Never falls back silently to SQLite when ``require_postgres=True``.
  - Never prints or returns database URLs or secrets.
  - All writes run inside atomic ``engine.begin()`` transactions.
  - Duplicate execution/workflow/event IDs upsert idempotently via PostgreSQL
    ``ON CONFLICT ... DO UPDATE``.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import Engine, text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
CERT_PATH = BACKEND_DIR / "certificates" / "prod-ca-2021.crt"


def resolve_database_url() -> Optional[str]:
    """Read DATABASE_URL from env or backend/.env without ever logging its value."""
    env_url = os.environ.get("DATABASE_URL")
    if env_url and env_url.strip():
        return env_url.strip()
    env_file = BACKEND_DIR / ".env"
    if env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("DATABASE_URL=") and not line.startswith("#"):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return None


def _parse_ts(raw: Any) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _to_json(val: Any) -> Optional[str]:
    if val is None:
        return None
    return json.dumps(val, default=str)


class PostgresAIPersistence:
    """Thread-safe repository persisting AI Engine records into Supabase PostgreSQL."""

    def __init__(
        self,
        database_url: Optional[str] = None,
        *,
        ssl_ca_path: Optional[Path | str] = CERT_PATH,
        require_postgres: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._require_postgres = require_postgres
        self._engine: Optional[Engine] = None
        self._configured = False
        self._init_error: Optional[str] = None

        resolved_url = database_url if database_url is not None else resolve_database_url()
        if not resolved_url:
            if require_postgres:
                raise RuntimeError(
                    "MEDORA_REQUIRE_POSTGRES=true, but DATABASE_URL is not configured in env or backend/.env."
                )
            self._init_error = "DATABASE_URL not configured"
            return

        try:
            from mediflow_orchestrator.pg8000_checkpointer import build_pg8000_engine

            ca = ssl_ca_path if (ssl_ca_path and Path(ssl_ca_path).is_file()) else None
            self._engine = build_pg8000_engine(resolved_url, ssl_ca_path=ca)
            self._configured = True
        except Exception as exc:
            self._init_error = f"{type(exc).__name__}: {exc}"
            if require_postgres:
                raise

    @property
    def is_configured(self) -> bool:
        return self._configured and self._engine is not None

    @property
    def engine(self) -> Optional[Engine]:
        return self._engine

    @property
    def init_error(self) -> Optional[str]:
        return self._init_error

    def health_check(self) -> Dict[str, Any]:
        if not self.is_configured or self._engine is None:
            return {
                "configured": False,
                "connected": False,
                "error": self._init_error or "Not configured",
            }
        try:
            with self._engine.connect() as conn:
                conn.execute(text("SELECT 1")).scalar_one()
                counts = {}
                for tbl in ("ai_executions", "ai_hospital_forecasts", "replanning_events", "lg_checkpoints"):
                    try:
                        counts[tbl] = int(conn.execute(text(f"SELECT COUNT(*) FROM public.{tbl}")).scalar_one())
                    except Exception:
                        counts[tbl] = None
            return {
                "configured": True,
                "connected": True,
                "dialect": self._engine.dialect.name,
                "driver": self._engine.dialect.driver,
                "table_counts": counts,
            }
        except Exception as exc:
            return {
                "configured": True,
                "connected": False,
                "error": f"{type(exc).__name__}",
            }

    def _lookup_emergency_uuid(self, conn: Any, emergency_code: str) -> Optional[str]:
        try:
            row = conn.execute(
                text("SELECT id FROM public.emergencies WHERE case_number = :code LIMIT 1"),
                {"code": emergency_code},
            ).fetchone()
            return str(row[0]) if row else None
        except Exception:
            return None

    def _lookup_hospital_uuid(self, conn: Any, hospital_code: str) -> Optional[str]:
        try:
            row = conn.execute(
                text("SELECT id FROM public.hospitals WHERE code = :code LIMIT 1"),
                {"code": hospital_code},
            ).fetchone()
            return str(row[0]) if row else None
        except Exception:
            return None

    def upsert_execution(self, rec: Dict[str, Any]) -> bool:
        """Persist or update an AI execution record in public.ai_executions."""
        if not self.is_configured or self._engine is None:
            if self._require_postgres:
                raise RuntimeError("PostgreSQL persistence is required but not configured.")
            return False

        res = rec.get("result") or {}
        emg_code = str(rec.get("emergency_id") or "")
        disp_top = ((res.get("dispatch_recommendation") or {}).get("recommended_hospital") or {}).get("hospital_id")
        opt_res = ((res.get("optimization_result") or {}).get("optimization_result") or {})
        opt_assigns = opt_res.get("patient_assignments") or []
        assigned_code = opt_assigns[0].get("assigned_hospital_id") if opt_assigns else None
        ml_vers = res.get("ml_model_versions") or {}

        with self._lock, self._engine.begin() as conn:
            emg_uuid = self._lookup_emergency_uuid(conn, emg_code) if emg_code else None
            conn.execute(
                text(
                    """
                    INSERT INTO public.ai_executions (
                        execution_id, workflow_id, optimization_id, previous_execution_id,
                        emergency_code, emergency_id, status, approval_status,
                        demand_model_version, recommended_hospital_code, assigned_hospital_code,
                        solver_status, excluded_hospital_codes, agent_statuses,
                        agents_payload, transitions, timeline, decision_history,
                        result_payload, requires_human_approval, automatic_dispatch_performed,
                        is_synthetic_data, completed_at, total_duration_ms
                    ) VALUES (
                        :execution_id, :workflow_id, :optimization_id, :previous_execution_id,
                        :emergency_code, CAST(:emergency_id AS uuid), :status, :approval_status,
                        :demand_model_version, :recommended_hospital_code, :assigned_hospital_code,
                        :solver_status, CAST(:excluded_hospital_codes AS jsonb), CAST(:agent_statuses AS jsonb),
                        CAST(:agents_payload AS jsonb), CAST(:transitions AS jsonb), CAST(:timeline AS jsonb),
                        CAST(:decision_history AS jsonb), CAST(:result_payload AS jsonb),
                        :requires_human_approval, :automatic_dispatch_performed,
                        :is_synthetic_data, :completed_at, :total_duration_ms
                    )
                    ON CONFLICT (execution_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        approval_status = EXCLUDED.approval_status,
                        demand_model_version = COALESCE(EXCLUDED.demand_model_version, ai_executions.demand_model_version),
                        recommended_hospital_code = COALESCE(EXCLUDED.recommended_hospital_code, ai_executions.recommended_hospital_code),
                        assigned_hospital_code = COALESCE(EXCLUDED.assigned_hospital_code, ai_executions.assigned_hospital_code),
                        solver_status = COALESCE(EXCLUDED.solver_status, ai_executions.solver_status),
                        excluded_hospital_codes = COALESCE(EXCLUDED.excluded_hospital_codes, ai_executions.excluded_hospital_codes),
                        agent_statuses = EXCLUDED.agent_statuses,
                        agents_payload = EXCLUDED.agents_payload,
                        transitions = EXCLUDED.transitions,
                        timeline = EXCLUDED.timeline,
                        decision_history = EXCLUDED.decision_history,
                        result_payload = COALESCE(EXCLUDED.result_payload, ai_executions.result_payload),
                        completed_at = COALESCE(EXCLUDED.completed_at, ai_executions.completed_at),
                        total_duration_ms = COALESCE(EXCLUDED.total_duration_ms, ai_executions.total_duration_ms),
                        updated_at = now()
                    """
                ),
                {
                    "execution_id": str(rec["execution_id"]),
                    "workflow_id": str(rec["workflow_id"]),
                    "optimization_id": res.get("optimization_id"),
                    "previous_execution_id": res.get("previous_execution_id"),
                    "emergency_code": emg_code,
                    "emergency_id": emg_uuid,
                    "status": str(rec.get("status") or "running"),
                    "approval_status": str(rec.get("approval_status") or "pending"),
                    "demand_model_version": ml_vers.get("emergency_demand"),
                    "recommended_hospital_code": disp_top,
                    "assigned_hospital_code": assigned_code,
                    "solver_status": opt_res.get("solver_status"),
                    "excluded_hospital_codes": _to_json(res.get("excluded_hospital_ids")),
                    "agent_statuses": _to_json(rec.get("agent_statuses")),
                    "agents_payload": _to_json(rec.get("agents")),
                    "transitions": _to_json(rec.get("transitions")),
                    "timeline": _to_json(rec.get("timeline")),
                    "decision_history": _to_json(rec.get("decision_history")),
                    "result_payload": _to_json(res) if res else None,
                    "requires_human_approval": bool(res.get("requires_human_approval", True)),
                    "automatic_dispatch_performed": bool(res.get("automatic_dispatch_performed", False)),
                    "is_synthetic_data": bool(res.get("is_synthetic_data", True)),
                    "completed_at": _parse_ts(rec.get("completed_at_utc")),
                    "total_duration_ms": rec.get("total_duration_ms"),
                },
            )
        return True

    def save_forecasts(self, items: List[Dict[str, Any]]) -> int:
        """Persist a batch of real ML forecast rows in public.ai_hospital_forecasts (single bulk round-trip)."""
        if not items:
            return 0
        if not self.is_configured or self._engine is None:
            if self._require_postgres:
                raise RuntimeError("PostgreSQL persistence is required but not configured.")
            return 0

        unique_codes = sorted({str(row["hospital_code"]) for row in items})
        with self._lock, self._engine.begin() as conn:
            hospital_map: Dict[str, Optional[str]] = {}
            if unique_codes:
                res = conn.execute(
                    text("SELECT code, id FROM public.hospitals")
                ).fetchall()
                for code, hid in res:
                    hospital_map[str(code)] = str(hid)

            params_batch = [
                {
                    "hospital_id": hospital_map.get(str(row["hospital_code"])),
                    "hospital_code": str(row["hospital_code"]),
                    "model_name": str(row["model_name"]),
                    "model_version": str(row["model_version"]),
                    "forecast_horizon_hours": int(row.get("forecast_horizon_hours", 3)),
                    "as_of_timestamp_utc": _parse_ts(row["as_of_timestamp_utc"]),
                    "target_start_timestamp_utc": _parse_ts(row.get("target_start_timestamp_utc")),
                    "target_end_timestamp_utc": _parse_ts(row.get("target_end_timestamp_utc")),
                    "predicted_at_utc": _parse_ts(row.get("predicted_at_utc")),
                    "feature_hash": str(row["feature_hash"]),
                    "prediction_raw": max(0.0, float(row["prediction_raw"])),
                    "prediction_rounded": int(row["prediction_rounded"]),
                    "operational_capacity": row.get("operational_capacity"),
                    "validation_status": str(row.get("validation_status", "VALID")),
                    "is_stale": bool(row.get("is_stale", False)),
                    "is_synthetic_data": bool(row.get("is_synthetic_data", True)),
                    "inputs_summary": _to_json(row.get("inputs_summary")),
                }
                for row in items
            ]
            # Multi-row VALUES INSERT in one network round-trip per batch
            value_tuples: List[str] = []
            flat_params: Dict[str, Any] = {}
            for i, p in enumerate(params_batch):
                value_tuples.append(
                    f"(CAST(:hid_{i} AS uuid), :hc_{i}, :mn_{i}, :mv_{i}, :fh_{i}, "
                    f":asof_{i}, :ts_{i}, :te_{i}, COALESCE(:pa_{i}, now()), :hash_{i}, "
                    f":pr_{i}, :prd_{i}, :cap_{i}, :vs_{i}, :st_{i}, :syn_{i}, CAST(:inp_{i} AS jsonb))"
                )
                flat_params[f"hid_{i}"] = p["hospital_id"]
                flat_params[f"hc_{i}"] = p["hospital_code"]
                flat_params[f"mn_{i}"] = p["model_name"]
                flat_params[f"mv_{i}"] = p["model_version"]
                flat_params[f"fh_{i}"] = p["forecast_horizon_hours"]
                flat_params[f"asof_{i}"] = p["as_of_timestamp_utc"]
                flat_params[f"ts_{i}"] = p["target_start_timestamp_utc"]
                flat_params[f"te_{i}"] = p["target_end_timestamp_utc"]
                flat_params[f"pa_{i}"] = p["predicted_at_utc"]
                flat_params[f"hash_{i}"] = p["feature_hash"]
                flat_params[f"pr_{i}"] = p["prediction_raw"]
                flat_params[f"prd_{i}"] = p["prediction_rounded"]
                flat_params[f"cap_{i}"] = p["operational_capacity"]
                flat_params[f"vs_{i}"] = p["validation_status"]
                flat_params[f"st_{i}"] = p["is_stale"]
                flat_params[f"syn_{i}"] = p["is_synthetic_data"]
                flat_params[f"inp_{i}"] = p["inputs_summary"]

            conn.execute(
                text(
                    "INSERT INTO public.ai_hospital_forecasts ("
                    "hospital_id, hospital_code, model_name, model_version, "
                    "forecast_horizon_hours, as_of_timestamp_utc, "
                    "target_start_timestamp_utc, target_end_timestamp_utc, "
                    "predicted_at_utc, feature_hash, prediction_raw, "
                    "prediction_rounded, operational_capacity, validation_status, "
                    "is_stale, is_synthetic_data, inputs_summary"
                    ") VALUES " + ", ".join(value_tuples)
                ),
                flat_params,
            )
        return len(items)

    def record_replanning_event(self, evt: Dict[str, Any]) -> bool:
        """Persist a dynamic replanning event in public.replanning_events."""
        if not self.is_configured or self._engine is None:
            if self._require_postgres:
                raise RuntimeError("PostgreSQL persistence is required but not configured.")
            return False

        emg_code = str(evt.get("emergency_code") or "")
        with self._lock, self._engine.begin() as conn:
            emg_uuid = self._lookup_emergency_uuid(conn, emg_code) if emg_code else None
            conn.execute(
                text(
                    """
                    INSERT INTO public.replanning_events (
                        event_id, previous_execution_id, new_execution_id,
                        previous_workflow_id, new_workflow_id, emergency_code,
                        emergency_id, trigger_type, excluded_hospital_codes,
                        previous_hospital_code, new_hospital_code, replan_version,
                        replanning_status, solver_status, reviewer_id, reason,
                        change_report, requires_human_approval,
                        automatic_dispatch_performed, occurred_at_utc
                    ) VALUES (
                        :event_id, :previous_execution_id, :new_execution_id,
                        :previous_workflow_id, :new_workflow_id, :emergency_code,
                        CAST(:emergency_id AS uuid), :trigger_type,
                        CAST(:excluded_hospital_codes AS jsonb),
                        :previous_hospital_code, :new_hospital_code, :replan_version,
                        :replanning_status, :solver_status, :reviewer_id, :reason,
                        CAST(:change_report AS jsonb), :requires_human_approval,
                        :automatic_dispatch_performed, COALESCE(:occurred_at_utc, now())
                    )
                    ON CONFLICT (event_id) DO UPDATE SET
                        new_execution_id = COALESCE(EXCLUDED.new_execution_id, replanning_events.new_execution_id),
                        new_workflow_id = COALESCE(EXCLUDED.new_workflow_id, replanning_events.new_workflow_id),
                        new_hospital_code = COALESCE(EXCLUDED.new_hospital_code, replanning_events.new_hospital_code),
                        replanning_status = EXCLUDED.replanning_status,
                        solver_status = COALESCE(EXCLUDED.solver_status, replanning_events.solver_status),
                        change_report = COALESCE(EXCLUDED.change_report, replanning_events.change_report)
                    """
                ),
                {
                    "event_id": str(evt["event_id"]),
                    "previous_execution_id": evt.get("previous_execution_id"),
                    "new_execution_id": evt.get("new_execution_id"),
                    "previous_workflow_id": evt.get("previous_workflow_id"),
                    "new_workflow_id": evt.get("new_workflow_id"),
                    "emergency_code": emg_code,
                    "emergency_id": emg_uuid,
                    "trigger_type": str(evt.get("trigger_type") or "OPERATIONAL_STATUS_CHANGED"),
                    "excluded_hospital_codes": _to_json(evt.get("excluded_hospital_codes")),
                    "previous_hospital_code": evt.get("previous_hospital_code"),
                    "new_hospital_code": evt.get("new_hospital_code"),
                    "replan_version": max(1, int(evt.get("replan_version", 2))),
                    "replanning_status": str(evt.get("replanning_status") or "REOPTIMIZED_PENDING_HUMAN_APPROVAL"),
                    "solver_status": evt.get("solver_status"),
                    "reviewer_id": evt.get("reviewer_id"),
                    "reason": evt.get("reason"),
                    "change_report": _to_json(evt.get("change_report")),
                    "requires_human_approval": bool(evt.get("requires_human_approval", True)),
                    "automatic_dispatch_performed": bool(evt.get("automatic_dispatch_performed", False)),
                    "occurred_at_utc": _parse_ts(evt.get("occurred_at_utc")),
                },
            )
        return True

    def list_executions(self, limit: int = 50) -> List[Dict[str, Any]]:
        if not self.is_configured or self._engine is None:
            return []
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT execution_id, workflow_id, optimization_id, previous_execution_id,
                           emergency_code, status, approval_status, demand_model_version,
                           recommended_hospital_code, assigned_hospital_code, solver_status,
                           agent_statuses, created_at, completed_at, total_duration_ms
                    FROM public.ai_executions
                    ORDER BY created_at DESC
                    LIMIT :lim
                    """
                ),
                {"lim": max(1, min(limit, 200))},
            ).mappings().fetchall()
        return [
            {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in dict(r).items()}
            for r in rows
        ]

    def list_forecasts(
        self,
        hospital_code: Optional[str] = None,
        model_name: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        if not self.is_configured or self._engine is None:
            return []
        clauses: List[str] = []
        params: Dict[str, Any] = {"lim": max(1, min(limit, 500))}
        if hospital_code:
            clauses.append("hospital_code = :hcode")
            params["hcode"] = hospital_code.strip().upper()
        if model_name:
            clauses.append("model_name = :mname")
            params["mname"] = model_name.strip()
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""
                    SELECT hospital_code, model_name, model_version, forecast_horizon_hours,
                           as_of_timestamp_utc, target_start_timestamp_utc, target_end_timestamp_utc,
                           predicted_at_utc, feature_hash, prediction_raw, prediction_rounded,
                           operational_capacity, validation_status, is_stale
                    FROM public.ai_hospital_forecasts
                    {where}
                    ORDER BY predicted_at_utc DESC
                    LIMIT :lim
                    """
                ),
                params,
            ).mappings().fetchall()
        return [
            {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in dict(r).items()}
            for r in rows
        ]

    def list_replanning_events(
        self,
        emergency_code: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        if not self.is_configured or self._engine is None:
            return []
        where = "WHERE emergency_code = :ecode" if emergency_code else ""
        params: Dict[str, Any] = {"lim": max(1, min(limit, 200))}
        if emergency_code:
            params["ecode"] = emergency_code.strip()
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""
                    SELECT event_id, previous_execution_id, new_execution_id,
                           previous_workflow_id, new_workflow_id, emergency_code,
                           trigger_type, excluded_hospital_codes, previous_hospital_code,
                           new_hospital_code, replan_version, replanning_status,
                           solver_status, reviewer_id, reason, change_report,
                           requires_human_approval, automatic_dispatch_performed,
                           occurred_at_utc
                    FROM public.replanning_events
                    {where}
                    ORDER BY occurred_at_utc DESC
                    LIMIT :lim
                    """
                ),
                params,
            ).mappings().fetchall()
        return [
            {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in dict(r).items()}
            for r in rows
        ]

    def list_db_hospitals(
        self,
        *,
        city: Optional[str] = None,
        operational_status: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Read verified hospital, resource, and on-duty staff records from Supabase PostgreSQL.

        Never invents or defaults missing bed capacities — missing resource rows are
        explicitly marked ``status: 'UNKNOWN'`` with ``None`` counts.
        """
        if not self.is_configured or self._engine is None:
            return []
        clauses: List[str] = []
        params: Dict[str, Any] = {"lim": max(1, min(limit, 200))}
        if city:
            clauses.append("LOWER(h.city) = LOWER(:city)")
            params["city"] = city.strip()
        if operational_status:
            clauses.append("LOWER(h.operational_status) = LOWER(:op_status)")
            params["op_status"] = operational_status.strip()
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        with self._engine.connect() as conn:
            hospitals = conn.execute(
                text(
                    f"""
                    SELECT id, code, name, address, city, state, postal_code,
                           latitude, longitude, phone, emergency_hotline, hospital_type,
                           trauma_level, operational_status, is_accepting_emergencies,
                           specialties, updated_at
                    FROM public.hospitals h
                    {where}
                    ORDER BY h.code ASC
                    LIMIT :lim
                    """
                ),
                params,
            ).mappings().fetchall()
            if not hospitals:
                return []

            res_rows = conn.execute(
                text(
                    """
                    SELECT hospital_id, resource_type, total_quantity, available_quantity,
                           reserved_quantity, version, last_verified_at
                    FROM public.hospital_resources
                    """
                )
            ).mappings().fetchall()
            staff_rows = conn.execute(
                text(
                    """
                    SELECT hospital_id, staff_role, department_specialty,
                           availability_status, COUNT(*) AS cnt
                    FROM public.hospital_staff
                    WHERE is_on_duty = true
                    GROUP BY hospital_id, staff_role, department_specialty, availability_status
                    """
                )
            ).mappings().fetchall()

        res_by_hid: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for r in res_rows:
            hid = str(r["hospital_id"])
            tot = int(r["total_quantity"])
            avail = int(r["available_quantity"])
            resv = int(r["reserved_quantity"])
            occ = tot - avail - resv
            res_by_hid.setdefault(hid, {})[str(r["resource_type"])] = {
                "status": "VERIFIED_BALANCE" if (tot >= 0 and avail >= 0 and resv >= 0 and occ >= 0) else "INCONSISTENT",
                "total": tot,
                "occupied": max(0, occ),
                "reserved": resv,
                "available": avail,
                "version": int(r["version"]),
                "last_verified_at": r["last_verified_at"].isoformat() if r["last_verified_at"] else None,
            }

        staff_by_hid: Dict[str, Dict[str, int]] = {}
        for s in staff_rows:
            hid = str(s["hospital_id"])
            bucket = staff_by_hid.setdefault(hid, {"on_duty_total": 0})
            cnt = int(s["cnt"])
            bucket["on_duty_total"] += cnt
            dept = str(s["department_specialty"] or "other").lower()
            bucket[dept] = bucket.get(dept, 0) + cnt

        def _pick(rmap: Dict[str, Dict[str, Any]], key: str) -> Dict[str, Any]:
            if key not in rmap:
                return {"status": "UNKNOWN", "total": None, "occupied": None, "reserved": None, "available": None, "last_verified_at": None}
            return rmap[key]

        out: List[Dict[str, Any]] = []
        for h in hospitals:
            hid = str(h["id"])
            rmap = res_by_hid.get(hid, {})
            out.append(
                {
                    "id": hid,
                    "hospital_code": h["code"],
                    "hospital_name": h["name"],
                    "city": h["city"],
                    "state": h["state"],
                    "address": h["address"],
                    "hospital_type": h["hospital_type"],
                    "trauma_level": h["trauma_level"],
                    "latitude": float(h["latitude"]),
                    "longitude": float(h["longitude"]),
                    "operational_status": h["operational_status"],
                    "is_accepting_emergencies": bool(h["is_accepting_emergencies"]),
                    "specialties": h["specialties"] or [],
                    "phone": h["phone"],
                    "emergency_hotline": h["emergency_hotline"],
                    "resources": {
                        "general_bed": _pick(rmap, "general_bed"),
                        "icu_bed": _pick(rmap, "icu_bed"),
                        "emergency_bed": _pick(rmap, "emergency_bed"),
                        "ventilator": _pick(rmap, "ventilator"),
                        "oxygen_unit": _pick(rmap, "oxygen_unit"),
                        "blood_unit": _pick(rmap, "blood_unit"),
                        "cardiac_monitor": _pick(rmap, "cardiac_monitor"),
                        "defibrillator": _pick(rmap, "defibrillator"),
                        "ct_scanner": _pick(rmap, "ct_scanner"),
                        "mri_scanner": _pick(rmap, "mri_scanner"),
                        "operating_theater": _pick(rmap, "operating_theater"),
                    },
                    "on_duty_staff": staff_by_hid.get(hid, {"on_duty_total": 0}),
                    "data_source": "supabase_postgresql_seeded_prototype",
                    "is_live_real_world_data": False,
                    "updated_at": h["updated_at"].isoformat() if h["updated_at"] else None,
                }
            )
        return out

    def list_db_emergencies(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Read persisted emergency rows directly from public.emergencies in Supabase PostgreSQL."""
        if not self.is_configured or self._engine is None:
            return []
        clauses: List[str] = []
        params: Dict[str, Any] = {"lim": max(1, min(limit, 200))}
        if status:
            clauses.append("LOWER(status) = LOWER(:st)")
            params["st"] = status.strip()
        if severity:
            clauses.append("LOWER(severity) = LOWER(:sv)")
            params["sv"] = severity.strip()
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""
                    SELECT id, case_number, emergency_type, severity, status,
                           description, pickup_address, pickup_latitude, pickup_longitude,
                           required_specialty, needs_icu, needs_ventilator, needs_oxygen,
                           reported_at, resolved_at
                    FROM public.emergencies
                    {where}
                    ORDER BY reported_at DESC
                    LIMIT :lim
                    """
                ),
                params,
            ).mappings().fetchall()
        return [
            {
                "id": str(r["id"]),
                "case_number": r["case_number"],
                "emergency_type": r["emergency_type"],
                "severity": r["severity"],
                "status": r["status"],
                "description": r["description"],
                "pickup_address": r["pickup_address"],
                "pickup_latitude": float(r["pickup_latitude"]),
                "pickup_longitude": float(r["pickup_longitude"]),
                "required_specialty": r["required_specialty"],
                "needs_icu": bool(r["needs_icu"]),
                "needs_ventilator": bool(r["needs_ventilator"]),
                "needs_oxygen": bool(r["needs_oxygen"]),
                "reported_at": r["reported_at"].isoformat() if r["reported_at"] else None,
                "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
                "data_source": "supabase_postgresql_seeded_prototype",
            }
            for r in rows
        ]

    def get_db_data_provenance(self, csv_first_hospitals: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Return honest provenance comparing Supabase PostgreSQL vs CSV/ML dataset."""
        if not self.is_configured or self._engine is None:
            return {
                "pg_connected": False,
                "pg_error": self._init_error or "Not configured",
                "synthetic_data_only": True,
                "is_live_hospital_data": False,
                "ml_models_trained_on_synthetic_data": True,
                "ml_forecasts_experimental": True,
            }
        try:
            with self._engine.connect() as conn:
                counts = {
                    t: int(conn.execute(text(f'SELECT COUNT(*) FROM public."{t}"')).scalar_one())
                    for t in (
                        "hospitals", "hospital_resources", "hospital_staff",
                        "emergencies", "allocations", "ambulances",
                        "patients", "users", "ai_executions",
                        "ai_hospital_forecasts", "replanning_events",
                    )
                }
                ver_row = conn.execute(
                    text("SELECT MIN(last_verified_at), MAX(last_verified_at) FROM public.hospital_resources")
                ).fetchone()
                inconsistent = int(
                    conn.execute(
                        text(
                            "SELECT COUNT(*) FROM public.hospital_resources "
                            "WHERE available_quantity < 0 OR reserved_quantity < 0 "
                            "OR available_quantity + reserved_quantity > total_quantity"
                        )
                    ).scalar_one()
                )
                pg_sample = conn.execute(
                    text("SELECT code, name, city, latitude, longitude FROM public.hospitals ORDER BY code ASC LIMIT 5")
                ).mappings().fetchall()
        except Exception as exc:
            return {
                "pg_connected": False,
                "pg_error": type(exc).__name__,
                "synthetic_data_only": True,
                "is_live_hospital_data": False,
            }

        mismatch_detected = False
        sample_comparison: List[Dict[str, Any]] = []
        if csv_first_hospitals:
            csv_by_code = {str(h.get("hospital_id") or "").upper(): h for h in csv_first_hospitals}
            for row in pg_sample:
                code = str(row["code"]).upper()
                ch = csv_by_code.get(code)
                if ch:
                    city_diff = str(ch.get("city") or "").lower() != str(row["city"] or "").lower()
                    if city_diff:
                        mismatch_detected = True
                    sample_comparison.append(
                        {
                            "hospital_code": code,
                            "pg_city": row["city"],
                            "pg_name": row["name"],
                            "csv_ml_city": ch.get("city"),
                            "csv_ml_name": ch.get("hospital_name"),
                            "cohort_mismatch": city_diff,
                        }
                    )

        return {
            "pg_connected": True,
            "synthetic_data_only": True,
            "is_live_hospital_data": False,
            "pg_data_classification": "seeded_synthetic_prototype_in_supabase_postgresql",
            "ml_models_trained_on_synthetic_data": True,
            "ml_forecasts_experimental": True,
            "forecast_used_as_capacity": False,
            "pg_table_counts": counts,
            "pg_resource_balance_inconsistent_rows": inconsistent,
            "pg_resource_last_verified_min": ver_row[0].isoformat() if ver_row and ver_row[0] else None,
            "pg_resource_last_verified_max": ver_row[1].isoformat() if ver_row and ver_row[1] else None,
            "pg_vs_ml_hospital_id_mismatch_detected": mismatch_detected,
            "cohort_sample_comparison": sample_comparison,
            "recommendation": (
                "Do NOT feed Supabase PostgreSQL hospital IDs into the current CSV-trained XGBoost pipelines; "
                "retrain and validate models on matching hospital records before enabling live DB-driven ML forecasts."
                if mismatch_detected
                else "Hospital cohorts match."
            ),
        }
