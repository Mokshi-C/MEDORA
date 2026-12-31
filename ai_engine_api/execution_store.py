"""Persistent SQLite-backed execution store, standardized agent records, and WebSocket hub.

Persists executions, agent I/O, communication transitions, approval decisions,
and UTC timelines in a local SQLite database outside ``mediflow_output/`` so
workflow history and duplicate-approval guards survive server restarts.
Durable production PostgreSQL persistence belongs to Member 2's backend layer.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import WebSocket

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATE_DB_PATH = PROJECT_ROOT / "ai_engine_api_state" / "medora_executions.db"

AGENT_META: Dict[str, Dict[str, str]] = {
    "emergency_intelligence": {
        "name": "Emergency Assessment",
        "description": "Checks patient details, urgency level, and required care.",
    },
    "hospital_intelligence": {
        "name": "Hospital Information",
        "description": "Reviews open hospitals, available beds, and expected demand.",
    },
    "intelligent_dispatch": {
        "name": "Hospital Recommendation",
        "description": "Matches patient needs, open beds, and distance to suggest hospitals.",
    },
    "resource_optimization": {
        "name": "Best Hospital Selection",
        "description": "Selects the best option while checking shared beds and staff.",
    },
    "multi_agent_orchestrator": {
        "name": "Coordination Process",
        "description": "Guides every step of the case and pauses for staff approval.",
    },
    "human_approval_gate": {
        "name": "Approval Required",
        "description": "Waits for an authorized team member to approve or reject.",
    },
    "dynamic_replanning": {
        "name": "Find Another Hospital",
        "description": "Checks for changes and prepares a backup hospital when needed.",
    },
}

DEFAULT_AGENT_KEYS = tuple(AGENT_META.keys())


def _empty_agent_record(agent_id: str, execution_id: str) -> Dict[str, Any]:
    meta = AGENT_META.get(agent_id, {"name": agent_id, "description": ""})
    return {
        "agent_id": agent_id,
        "agent_name": meta["name"],
        "description": meta["description"],
        "execution_id": execution_id,
        "status": "not_executed",
        "input": None,
        "processing_details": None,
        "output": None,
        "logs": [],
        "started_at": None,
        "completed_at": None,
        "duration_ms": None,
        "error": None,
    }


class ExecutionStore:
    """Thread-safe execution, approval & workflow store with SQLite restart persistence."""

    def __init__(self, db_path: Path = STATE_DB_PATH, max_records: int = 200) -> None:
        self._lock = threading.Lock()
        self._max_records = max_records
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._executions: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._latest_by_emergency: Dict[str, str] = {}
        self._latest_agent_statuses: Dict[str, str] = {k: "idle" for k in DEFAULT_AGENT_KEYS}
        self._latest_execution_id: Optional[str] = None
        self._init_db()
        self._load_from_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16000;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS executions (
                    execution_id TEXT PRIMARY KEY,
                    created_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS emergencies (
                    emergency_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    registered_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_emergencies_status_registered ON emergencies (status, registered_at_utc DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS hospital_overrides (
                    hospital_id TEXT PRIMARY KEY,
                    updated_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS allocation_history (
                    allocation_id TEXT PRIMARY KEY,
                    execution_id TEXT NOT NULL,
                    emergency_id TEXT NOT NULL,
                    hospital_id TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    bed_type_reserved TEXT NOT NULL,
                    ventilator_reserved INTEGER NOT NULL DEFAULT 0,
                    reserved_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_alloc_hist_emergency ON allocation_history (emergency_id, reserved_at_utc DESC)"
            )
            conn.commit()

    def _load_from_db(self) -> None:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT execution_id, payload_json FROM executions ORDER BY created_at_utc ASC"
            ).fetchall()
        for eid, raw in rows[-self._max_records:]:
            try:
                rec = json.loads(raw)
                self._executions[eid] = rec
                self._order.append(eid)
                emg_id = str(rec.get("emergency_id") or "").strip()
                if emg_id:
                    self._latest_by_emergency[emg_id] = eid
            except Exception:
                continue
        if self._order:
            latest = self._order[-1]
            self._latest_execution_id = latest
            self._latest_agent_statuses = dict(
                self._executions[latest].get("agent_statuses", {k: "idle" for k in DEFAULT_AGENT_KEYS})
            )

    def _persist(self, rec: Dict[str, Any]) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO executions (execution_id, created_at_utc, payload_json)
                    VALUES (?, ?, ?)
                    """,
                    (rec["execution_id"], rec["created_at_utc"], json.dumps(rec)),
                )
                conn.commit()
        except Exception:
            pass

    def create(self, execution_id: str, emergency_id: str, workflow_id: str) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        rec: Dict[str, Any] = {
            "execution_id": execution_id,
            "emergency_id": emergency_id,
            "workflow_id": workflow_id,
            "status": "running",
            "approval_status": "pending",
            "workflow_resume_status": "not_started",
            "workflow_resume_error": None,
            "created_at_utc": now,
            "updated_at_utc": now,
            "completed_at_utc": None,
            "total_duration_ms": None,
            "agent_statuses": {k: "idle" for k in DEFAULT_AGENT_KEYS},
            "agents": {k: _empty_agent_record(k, execution_id) for k in DEFAULT_AGENT_KEYS},
            "transitions": [],
            "timeline": [],
            "decision_history": [],
            "result": None,
        }
        with self._lock:
            self._executions[execution_id] = rec
            self._order.append(execution_id)
            emg_key = str(emergency_id or "").strip()
            if emg_key:
                self._latest_by_emergency[emg_key] = execution_id
            if len(self._order) > self._max_records:
                oldest = self._order.pop(0)
                self._executions.pop(oldest, None)
            self._latest_execution_id = execution_id
            self._latest_agent_statuses = dict(rec["agent_statuses"])
            self._persist(rec)
        return rec

    def set_agent_record(
        self,
        execution_id: str,
        agent_id: str,
        *,
        status: str,
        input_data: Any = None,
        processing_details: Optional[Dict[str, Any]] = None,
        output_data: Any = None,
        started_at: Optional[str] = None,
        completed_at: Optional[str] = None,
        duration_ms: Optional[float] = None,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return
            agent_rec = rec["agents"].setdefault(agent_id, _empty_agent_record(agent_id, execution_id))
            agent_rec["status"] = status
            if input_data is not None:
                agent_rec["input"] = input_data
            if processing_details is not None:
                agent_rec["processing_details"] = processing_details
            if output_data is not None:
                agent_rec["output"] = output_data
            if started_at is not None:
                agent_rec["started_at"] = started_at
            if completed_at is not None:
                agent_rec["completed_at"] = completed_at
            if duration_ms is not None:
                agent_rec["duration_ms"] = round(float(duration_ms), 2)
            agent_rec["error"] = error
            rec["agent_statuses"][agent_id] = status
            if self._latest_execution_id == execution_id:
                self._latest_agent_statuses = dict(rec["agent_statuses"])
            self._persist(rec)

    def record_transition(
        self,
        execution_id: str,
        source_agent: str,
        destination_agent: str,
        data_transferred: str,
        status: str = "completed",
    ) -> None:
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return
            rec.setdefault("transitions", []).append(
                {
                    "source_agent": source_agent,
                    "destination_agent": destination_agent,
                    "data_transferred": data_transferred,
                    "status": status,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                }
            )
            self._persist(rec)

    def record_decision(
        self,
        execution_id: str,
        approval_status: str,
        decision_entry: Dict[str, Any],
        workflow_status: str,
        *,
        workflow_resume_status: str = "resumed",
        workflow_resume_error: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return None
            rec["approval_status"] = approval_status
            rec["status"] = workflow_status
            rec["workflow_resume_status"] = workflow_resume_status
            rec["workflow_resume_error"] = workflow_resume_error
            rec["updated_at_utc"] = now
            if approval_status in ("approved", "rejected", "escalated_external", "cancelled"):
                rec["completed_at_utc"] = now
            rec.setdefault("decision_history", []).append(decision_entry)
            self._persist(rec)
            return rec

    def update_resume_status(
        self,
        execution_id: str,
        *,
        workflow_status: str,
        workflow_resume_status: str,
        workflow_resume_error: Optional[str] = None,
        langgraph_status: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update workflow resume outcome without duplicating the saved human approval decision."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return None
            rec["status"] = workflow_status
            rec["workflow_resume_status"] = workflow_resume_status
            rec["workflow_resume_error"] = workflow_resume_error
            rec["updated_at_utc"] = now
            if langgraph_status and rec.get("decision_history"):
                rec["decision_history"][-1]["langgraph_status"] = langgraph_status
            if rec.get("decision_history"):
                rec["decision_history"][-1]["workflow_resume_status"] = workflow_resume_status
            self._persist(rec)
            return rec

    def record_event(
        self,
        execution_id: str,
        event_type: str,
        message: str,
        agent: Optional[str] = None,
        agent_status: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        event = {
            "execution_id": execution_id,
            "event_type": event_type,
            "agent": agent,
            "status": agent_status,
            "message": message,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "details": details or {},
        }
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is not None:
                rec["timeline"].append(event)
                rec["updated_at_utc"] = event["timestamp_utc"]
                if agent:
                    agent_rec = rec["agents"].setdefault(agent, _empty_agent_record(agent, execution_id))
                    agent_rec["logs"].append(
                        {
                            "timestamp_utc": event["timestamp_utc"],
                            "event_type": event_type,
                            "status": agent_status,
                            "message": message,
                        }
                    )
                    if agent_status:
                        rec["agent_statuses"][agent] = agent_status
                        agent_rec["status"] = agent_status
                if self._latest_execution_id == execution_id:
                    self._latest_agent_statuses = dict(rec["agent_statuses"])
                self._persist(rec)
        return event

    def finalize(self, execution_id: str, status: str, result: Dict[str, Any]) -> None:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is not None:
                rec["status"] = status
                rec["updated_at_utc"] = now_iso
                rec["completed_at_utc"] = now_iso
                try:
                    start_dt = datetime.fromisoformat(rec["created_at_utc"].replace("Z", "+00:00"))
                    rec["total_duration_ms"] = round((now - start_dt).total_seconds() * 1000.0, 2)
                except Exception:
                    rec["total_duration_ms"] = None
                rec["result"] = result
                self._persist(rec)

    @staticmethod
    def _with_derived_legacy_stages(rec: Dict[str, Any]) -> Dict[str, Any]:
        """Derive Stages 5 & 6 read-only for older pre-7-stage executions (never mutates DB)."""
        agents = dict(rec.get("agents") or {})
        statuses = dict(rec.get("agent_statuses") or {})
        res = rec.get("result") or {}
        lg = res.get("langgraph_workflow") or {}
        tl = rec.get("timeline") or []
        eid = rec["execution_id"]

        wf_evt = next((e for e in tl if e.get("event_type") in ("workflow_started", "workflow_unavailable")), None)
        ap_evt = next((e for e in tl if e.get("event_type") == "approval_required"), None)

        if "multi_agent_orchestrator" not in agents:
            wf_interrupted = bool(lg.get("interrupted_for_human_approval"))
            wf_st = "interrupted" if wf_interrupted else (
                "completed" if rec.get("approval_status") == "approved" else (
                    "failed" if res.get("langgraph_error") else (
                        "awaiting_human_approval" if rec.get("status") == "awaiting_human_approval" else rec.get("status", "not_executed")
                    )
                )
            )
            a5 = _empty_agent_record("multi_agent_orchestrator", eid)
            a5["status"] = wf_st
            a5["started_at"] = (wf_evt or {}).get("timestamp_utc") or rec.get("created_at_utc")
            a5["completed_at"] = (wf_evt or {}).get("timestamp_utc") or rec.get("completed_at_utc")
            a5["output"] = {
                "workflow_id": rec.get("workflow_id"),
                "pipeline_status": lg.get("pipeline_status") or rec.get("status"),
                "interrupted_for_human_approval": wf_interrupted,
                "derived_from_legacy_execution": True,
            } if (lg or rec.get("workflow_id")) else None
            a5["error"] = res.get("langgraph_error")
            agents["multi_agent_orchestrator"] = a5
            statuses["multi_agent_orchestrator"] = wf_st

        if "human_approval_gate" not in agents:
            appr_raw = str(rec.get("approval_status") or "pending").lower()
            ap_st = (
                "completed" if appr_raw == "approved" else (
                    "rejected" if appr_raw == "rejected" else (
                        "escalated_external" if appr_raw == "escalated_external" else (
                            "awaiting_human_approval" if rec.get("status") == "awaiting_human_approval" else "not_executed"
                        )
                    )
                )
            )
            a6 = _empty_agent_record("human_approval_gate", eid)
            a6["status"] = ap_st
            a6["started_at"] = (ap_evt or {}).get("timestamp_utc") or rec.get("completed_at_utc")
            a6["completed_at"] = rec.get("completed_at_utc") if appr_raw in ("approved", "rejected", "escalated_external") else None
            a6["output"] = {
                "status": str(rec.get("approval_status") or "pending").upper(),
                "workflow_id": rec.get("workflow_id"),
                "derived_from_legacy_execution": True,
            }
            agents["human_approval_gate"] = a6
            statuses["human_approval_gate"] = ap_st

        return {**rec, "agents": agents, "agent_statuses": statuses}

    def get(self, execution_id: str, *, include_raw: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return None
            norm = self._with_derived_legacy_stages(rec)
            if include_raw:
                return norm
            # Slim projection for fast UI reads (omits bulky raw result/input dumps).
            slim_agents: Dict[str, Any] = {}
            for aid, a in (norm.get("agents") or {}).items():
                slim_agents[aid] = {
                    k: v
                    for k, v in a.items()
                    if k not in ("input", "output", "processing_details")
                }
            return {
                **{k: v for k, v in norm.items() if k != "result"},
                "agents": slim_agents,
                "has_result": norm.get("result") is not None,
            }

    def get_agent_record(self, execution_id: str, agent_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return None
            norm = self._with_derived_legacy_stages(rec)
            return norm["agents"].get(agent_id) or _empty_agent_record(agent_id, execution_id)

    def list_pending_approvals(self) -> List[Dict[str, Any]]:
        with self._lock:
            out: List[Dict[str, Any]] = []
            for eid in reversed(self._order):
                rec = self._executions.get(eid)
                if not rec:
                    continue
                if rec.get("approval_status") == "pending" and rec.get("status") == "awaiting_human_approval":
                    res = rec.get("result") or {}
                    emg = res.get("emergency_assessment") or {}
                    disp = res.get("dispatch_recommendation") or {}
                    top = disp.get("recommended_hospital")
                    out.append(
                        {
                            "execution_id": rec["execution_id"],
                            "workflow_id": rec["workflow_id"],
                            "emergency_id": rec["emergency_id"],
                            "patient_id": emg.get("patient_id"),
                            "severity": emg.get("clinician_confirmed_severity"),
                            "required_specialty": emg.get("required_specialty"),
                            "required_bed_type": emg.get("required_bed_type"),
                            "requires_icu": emg.get("requires_icu"),
                            "requires_ventilator": emg.get("requires_ventilator"),
                            "recommended_hospital_id": top.get("hospital_id") if isinstance(top, dict) else None,
                            "distance_km": top.get("distance_km") if isinstance(top, dict) else None,
                            "approval_status": rec.get("approval_status"),
                            "created_at_utc": rec.get("created_at_utc"),
                        }
                    )
            return out

    def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order[-limit:]))
            return [
                {
                    "execution_id": self._executions[eid]["execution_id"],
                    "emergency_id": self._executions[eid]["emergency_id"],
                    "workflow_id": self._executions[eid]["workflow_id"],
                    "status": self._executions[eid]["status"],
                    "approval_status": self._executions[eid].get("approval_status", "pending"),
                    "created_at_utc": self._executions[eid]["created_at_utc"],
                    "completed_at_utc": self._executions[eid]["completed_at_utc"],
                    "agent_statuses": dict(self._executions[eid]["agent_statuses"]),
                }
                for eid in ids
                if eid in self._executions
            ]

    def get_agents_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "latest_execution_id": self._latest_execution_id,
                "agents": dict(self._latest_agent_statuses),
                "total_executions_recorded": len(self._executions),
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            }

    # ------------------------------------------------------------------
    # Persistent Emergency Registration Registry (SQLite-backed)
    # ------------------------------------------------------------------

    def register_emergency(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Insert a validated emergency record; raises ValueError on duplicate ID."""
        now_iso = datetime.now(timezone.utc).isoformat()
        eid = str(record["emergency_id"]).strip()
        stored: Dict[str, Any] = {
            **record,
            "emergency_id": eid,
            "status": str(record.get("status") or "registered"),
            "registered_at_utc": record.get("registered_at_utc") or now_iso,
            "updated_at_utc": now_iso,
            "latest_execution_id": record.get("latest_execution_id"),
            "latest_workflow_id": record.get("latest_workflow_id"),
            "latest_optimization_id": record.get("latest_optimization_id"),
            "error_message": record.get("error_message"),
        }
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO emergencies (
                            emergency_id, status, severity, registered_at_utc, updated_at_utc, payload_json
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            eid,
                            stored["status"],
                            str(stored["severity"]),
                            stored["registered_at_utc"],
                            stored["updated_at_utc"],
                            json.dumps(stored),
                        ),
                    )
                    conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Emergency with emergency_id '{eid}' is already registered.") from exc
        return stored

    def get_emergency(self, emergency_id: str) -> Optional[Dict[str, Any]]:
        eid = str(emergency_id).strip()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT payload_json FROM emergencies WHERE emergency_id = ?",
                    (eid,),
                ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def list_emergencies(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 50,
    ) -> tuple[List[Dict[str, Any]], int]:
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            with self._connect() as conn:
                total = int(
                    conn.execute(f"SELECT COUNT(*) FROM emergencies {where_sql}", params).fetchone()[0]
                )
                rows = conn.execute(
                    f"SELECT payload_json FROM emergencies {where_sql} ORDER BY registered_at_utc DESC LIMIT ?",
                    [*params, int(limit)],
                ).fetchall()
        return [json.loads(r[0]) for r in rows], total

    def update_emergency(self, emergency_id: str, **updates: Any) -> Optional[Dict[str, Any]]:
        eid = str(emergency_id).strip()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT payload_json FROM emergencies WHERE emergency_id = ?",
                    (eid,),
                ).fetchone()
                if row is None:
                    return None
                rec = json.loads(row[0])
                rec.update(updates)
                rec["updated_at_utc"] = now_iso
                conn.execute(
                    """
                    UPDATE emergencies
                    SET status = ?, severity = ?, updated_at_utc = ?, payload_json = ?
                    WHERE emergency_id = ?
                    """,
                    (
                        str(rec.get("status") or "registered"),
                        str(rec.get("severity") or ""),
                        now_iso,
                        json.dumps(rec),
                        eid,
                    ),
                )
                conn.commit()
        return rec

    # ------------------------------------------------------------------
    # Persistent Hospital Status & Capacity Overrides (SQLite-backed)
    # ------------------------------------------------------------------

    def upsert_hospital_override(self, hospital_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        """Merge and persist status/resource overrides without mutating source CSVs."""
        hid = str(hospital_id).strip().upper()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT payload_json FROM hospital_overrides WHERE hospital_id = ?",
                    (hid,),
                ).fetchone()
                current = json.loads(row[0]) if row else {"hospital_id": hid}
                current.update(changes)
                current["hospital_id"] = hid
                current["updated_at_utc"] = now_iso
                conn.execute(
                    """
                    INSERT OR REPLACE INTO hospital_overrides (hospital_id, updated_at_utc, payload_json)
                    VALUES (?, ?, ?)
                    """,
                    (hid, now_iso, json.dumps(current)),
                )
                conn.commit()
        return current

    def get_hospital_overrides(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT hospital_id, payload_json FROM hospital_overrides"
                ).fetchall()
        return {hid: json.loads(raw) for hid, raw in rows}

    def get_latest_execution_for_emergency(self, emergency_id: str) -> Optional[Dict[str, Any]]:
        eid = str(emergency_id).strip()
        with self._lock:
            exec_id = self._latest_by_emergency.get(eid)
            if exec_id and exec_id in self._executions:
                return self._with_derived_legacy_stages(self._executions[exec_id])
            for scan_id in reversed(self._order):
                rec = self._executions.get(scan_id)
                if rec and str(rec.get("emergency_id") or "") == eid:
                    self._latest_by_emergency[eid] = scan_id
                    return self._with_derived_legacy_stages(rec)
        return None

    def find_pending_executions_for_hospital(self, hospital_id: str) -> List[Dict[str, Any]]:
        hid = str(hospital_id).strip().upper()
        matched: List[Dict[str, Any]] = []
        with self._lock:
            for exec_id in reversed(self._order):
                rec = self._executions.get(exec_id)
                if not rec:
                    continue
                if rec.get("approval_status") != "pending":
                    continue
                res = rec.get("result") or {}
                disp_top = (res.get("dispatch_recommendation") or {}).get("recommended_hospital")
                rec_hid = str((disp_top or {}).get("hospital_id") or "").upper()
                opt_assigns = ((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or []
                assigned_hids = {str(a.get("assigned_hospital_id") or "").upper() for a in opt_assigns if isinstance(a, dict)}
                if rec_hid == hid or hid in assigned_hids:
                    matched.append(
                        {
                            "execution_id": rec["execution_id"],
                            "emergency_id": rec["emergency_id"],
                            "workflow_id": rec["workflow_id"],
                            "status": rec["status"],
                        }
                    )
        return matched

    def mark_execution_needs_reassessment(self, execution_id: str, reason: str, hospital_id: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rec = self._executions.get(execution_id)
            if rec is None:
                return
            rec["needs_reassessment"] = True
            rec["reassessment_reason"] = reason
            rec["reassessment_hospital_id"] = str(hospital_id).strip().upper()
            rec["updated_at_utc"] = now_iso
            self._persist(rec)

    def clear_hospital_override(self, hospital_id: str) -> bool:
        hid = str(hospital_id).strip().upper()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM hospital_overrides WHERE hospital_id = ?",
                    (hid,),
                )
                conn.commit()
        return cur.rowcount > 0

    def reserve_hospital_capacity_atomic(
        self,
        *,
        hospital_id: str,
        base_hospital_record: Dict[str, Any],
        required_bed_type: str,
        requires_icu: bool,
        requires_ventilator: bool,
        emergency_id: str,
        execution_id: str,
        reviewer_id: str,
    ) -> tuple[bool, Dict[str, Any]]:
        """Atomically re-verify live capacity and reserve 1 bed (+ ventilator if required).

        Uses SQLite ``BEGIN IMMEDIATE`` to prevent double allocation across concurrent
        approval requests. Never fabricates capacity or modifies source CSV files.
        """
        from uuid import uuid4

        hid = str(hospital_id).strip().upper()
        bed_norm = str(required_bed_type or "general").strip().lower()
        need_icu = bool(requires_icu) or bed_norm == "icu"
        need_field = (
            "available_icu_beds"
            if need_icu
            else ("available_emergency_beds" if bed_norm == "emergency" else "available_general_beds")
        )
        need_vent = bool(requires_ventilator)
        now_iso = datetime.now(timezone.utc).isoformat()

        base_obs = base_hospital_record.get("observed_dispatchable_resources") or {}
        base_da = base_hospital_record.get("dispatch_assessment") or {}

        with self._lock:
            conn = self._connect()
            try:
                conn.isolation_level = None
                conn.execute("BEGIN IMMEDIATE")

                existing_alloc = conn.execute(
                    "SELECT allocation_id, hospital_id FROM allocation_history WHERE emergency_id = ? LIMIT 1",
                    (str(emergency_id),),
                ).fetchone()
                if existing_alloc is not None:
                    conn.execute("ROLLBACK")
                    return False, {
                        "code": "DOUBLE_ALLOCATION_BLOCKED",
                        "message": f"Emergency '{emergency_id}' already has an active bed reservation ({existing_alloc[0]} at {existing_alloc[1]}).",
                    }

                ov_row = conn.execute(
                    "SELECT payload_json FROM hospital_overrides WHERE hospital_id = ?",
                    (hid,),
                ).fetchone()
                current_ov = json.loads(ov_row[0]) if ov_row else {"hospital_id": hid}

                cur_status = str(current_ov.get("operating_status") or base_da.get("operating_status") or "Operational")
                if cur_status == "Completely Unavailable":
                    conn.execute("ROLLBACK")
                    return False, {
                        "code": "HOSPITAL_UNAVAILABLE",
                        "message": f"Hospital {hid} is currently closed / unavailable. Run Dynamic Replanning to select an alternative hospital.",
                        "operating_status": cur_status,
                    }

                before_counts = {
                    "available_general_beds": int(
                        current_ov["available_general_beds"]
                        if current_ov.get("available_general_beds") is not None
                        else (base_obs.get("available_general_beds") or 0)
                    ),
                    "available_icu_beds": int(
                        current_ov["available_icu_beds"]
                        if current_ov.get("available_icu_beds") is not None
                        else (base_obs.get("available_icu_beds") or 0)
                    ),
                    "available_emergency_beds": int(
                        current_ov["available_emergency_beds"]
                        if current_ov.get("available_emergency_beds") is not None
                        else (base_obs.get("available_emergency_beds") or 0)
                    ),
                    "available_ventilators": int(
                        current_ov["available_ventilators"]
                        if current_ov.get("available_ventilators") is not None
                        else (base_obs.get("available_ventilators") or 0)
                    ),
                }

                if before_counts[need_field] < 1:
                    conn.execute("ROLLBACK")
                    return False, {
                        "code": "CAPACITY_NO_LONGER_AVAILABLE",
                        "message": f"Hospital {hid} no longer has an available {need_field.replace('available_', '').replace('_', ' ')}. Run Dynamic Replanning to choose another suitable hospital.",
                        "before_counts": before_counts,
                    }

                if need_vent and before_counts["available_ventilators"] < 1:
                    conn.execute("ROLLBACK")
                    return False, {
                        "code": "VENTILATOR_NO_LONGER_AVAILABLE",
                        "message": f"Hospital {hid} no longer has an available ventilator. Run Dynamic Replanning to choose another suitable hospital.",
                        "before_counts": before_counts,
                    }

                after_counts = dict(before_counts)
                after_counts[need_field] = before_counts[need_field] - 1
                if need_vent:
                    after_counts["available_ventilators"] = before_counts["available_ventilators"] - 1

                current_ov["hospital_id"] = hid
                current_ov["operating_status"] = cur_status
                current_ov[need_field] = after_counts[need_field]
                if need_vent:
                    current_ov["available_ventilators"] = after_counts["available_ventilators"]
                current_ov["updated_at_utc"] = now_iso

                conn.execute(
                    """
                    INSERT OR REPLACE INTO hospital_overrides (hospital_id, updated_at_utc, payload_json)
                    VALUES (?, ?, ?)
                    """,
                    (hid, now_iso, json.dumps(current_ov)),
                )

                allocation_id = f"ALLOC-{uuid4().hex[:10].upper()}"
                reservation = {
                    "allocation_id": allocation_id,
                    "execution_id": execution_id,
                    "emergency_id": emergency_id,
                    "hospital_id": hid,
                    "reviewer_id": reviewer_id,
                    "bed_type_reserved": "icu" if need_icu else bed_norm,
                    "bed_field_decremented": need_field,
                    "ventilator_reserved": need_vent,
                    "before_counts": before_counts,
                    "after_counts": after_counts,
                    "reserved_at_utc": now_iso,
                    "reservation_scope": "local_operational_override_store",
                }
                conn.execute(
                    """
                    INSERT INTO allocation_history (
                        allocation_id, execution_id, emergency_id, hospital_id,
                        reviewer_id, bed_type_reserved, ventilator_reserved, reserved_at_utc, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        allocation_id,
                        execution_id,
                        emergency_id,
                        hid,
                        reviewer_id,
                        reservation["bed_type_reserved"],
                        1 if need_vent else 0,
                        now_iso,
                        json.dumps(reservation),
                    ),
                )
                conn.execute("COMMIT")
                return True, reservation
            except Exception as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                return False, {
                    "code": "RESERVATION_ERROR",
                    "message": f"Failed to reserve hospital capacity: {exc}",
                }
            finally:
                conn.close()

    def release_hospital_reservation(self, reservation: Dict[str, Any]) -> None:
        """Compensating rollback if workflow resume fails after atomic bed reservation."""
        hid = str(reservation.get("hospital_id") or "").strip().upper()
        alloc_id = str(reservation.get("allocation_id") or "")
        field = str(reservation.get("bed_field_decremented") or "")
        need_vent = bool(reservation.get("ventilator_reserved"))
        if not hid or not field:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.isolation_level = None
                conn.execute("BEGIN IMMEDIATE")
                ov_row = conn.execute(
                    "SELECT payload_json FROM hospital_overrides WHERE hospital_id = ?",
                    (hid,),
                ).fetchone()
                if ov_row:
                    ov = json.loads(ov_row[0])
                    if ov.get(field) is not None:
                        ov[field] = int(ov[field]) + 1
                    if need_vent and ov.get("available_ventilators") is not None:
                        ov["available_ventilators"] = int(ov["available_ventilators"]) + 1
                    ov["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        "UPDATE hospital_overrides SET updated_at_utc = ?, payload_json = ? WHERE hospital_id = ?",
                        (ov["updated_at_utc"], json.dumps(ov), hid),
                    )
                if alloc_id:
                    conn.execute("DELETE FROM allocation_history WHERE allocation_id = ?", (alloc_id,))
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            finally:
                conn.close()

    def list_allocation_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT payload_json FROM allocation_history ORDER BY reserved_at_utc DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [json.loads(r[0]) for r in rows]


class WebSocketManager:
    """Async WebSocket hub pushing live execution events to connected UI clients."""

    def __init__(self) -> None:
        self._connections: Set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, event: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)

    def broadcast_threadsafe(self, event: Dict[str, Any]) -> None:
        if self._loop is None or not self._connections:
            return
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(event), self._loop)
        except Exception:
            pass
