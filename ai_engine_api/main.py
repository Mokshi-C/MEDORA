"""MEDORA / MediFlow AI — Centralized FastAPI AI Engine & Multi-Agent Bridge.

Wraps Member 1's existing Phases 1-9 AI Engine (zero retraining, zero mocks, zero
overwrites of Member 2's backend/database/Alembic files). Loads all 3 trained
XGBoost pipelines once during startup, exposes dedicated prediction endpoints,
orchestrates all agents with real UTC timelines, and streams live WebSocket events.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys

logger = logging.getLogger("medora.ai_engine")
import threading
import time
from contextlib import asynccontextmanager

if sys.platform == "win32" and os.environ.get("MEDORA_ALLOW_PYARROW") != "1":
    # Prevent optional pyarrow (21.x in Anaconda) Abseil/Protobuf DLLs from colliding
    # with OR-Tools 9.15 CP-SAT native DLLs on Windows. Zero impact on Linux/Docker/Colab.
    sys.modules.setdefault("pyarrow", None)
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ai_engine_api.auth import (
    AuthenticatedUser,
    Role,
    admin_update_user_role,
    admin_update_user_status,
    authenticate_local_user,
    authenticate_websocket,
    clear_session_cookie,
    configure_user_db_engine,
    create_medora_access_token,
    get_auth_config,
    get_current_user,
    is_hospital_admin_for,
    list_db_users,
    public_auth_status,
    register_local_user,
    require_hospital_scope,
    require_roles,
    set_session_cookie,
    upsert_google_user,
    verify_google_id_token,
)
from ai_engine_api.execution_store import ExecutionStore, WebSocketManager
from ai_engine_api.model_service import ModelService
from ai_engine_api.security import (
    SlidingWindowRateLimiter,
    sanitize_public_text,
    security_headers_payload,
    verify_optional_api_key,
)
from integration_contract.adapter import MediFlowAIEngineAdapter
from integration_contract.schemas import (
    BatchDispatchOptimizationRequest,
    DynamicReplanningRequest,
    EscalationActionRequest,
    HospitalIntelligenceQueryRequest,
    SingleDispatchRecommendationRequest,
    WorkflowResumeApprovalRequest,
    WorkflowStartRequest,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

from ai_engine_api.pg_persistence import PostgresAIPersistence
from mediflow_orchestrator.checkpoint import create_persistent_checkpointer
from mediflow_orchestrator.pg8000_checkpointer import Pg8000CheckpointSaver

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
ML_VALIDATION_PATH = PROJECT_ROOT / "phase8_output" / "ml_validation_report.json"
BENCHMARK_PATH = PROJECT_ROOT / "phase8_output" / "phase8_benchmark_report.json"
CHECKPOINT_DB_PATH = Path(
    os.environ.get(
        "MEDORA_CHECKPOINT_DB_PATH",
        str(PROJECT_ROOT / "ai_engine_api_state" / "langgraph_checkpoints.db"),
    )
)
_LANGGRAPH_PG_URL = os.environ.get("LANGGRAPH_POSTGRES_URL") or None
_REQUIRE_PG = os.environ.get("MEDORA_REQUIRE_POSTGRES", "").strip().lower() in ("1", "true", "yes")
_USE_PG_CHECKPOINTER = os.environ.get("MEDORA_USE_PG_CHECKPOINTER", "").strip().lower() in ("1", "true", "yes")

_pg_persistence = PostgresAIPersistence(require_postgres=_REQUIRE_PG)
configure_user_db_engine(lambda: _pg_persistence.engine)
if _LANGGRAPH_PG_URL:
    _checkpointer = create_persistent_checkpointer(
        CHECKPOINT_DB_PATH,
        postgres_url=_LANGGRAPH_PG_URL,
        require_postgres=_REQUIRE_PG,
        ssl_ca_path=PROJECT_ROOT / "backend" / "certificates" / "prod-ca-2021.crt",
        run_postgres_setup=False,
    )
elif (_USE_PG_CHECKPOINTER or _REQUIRE_PG) and _pg_persistence.is_configured and _pg_persistence.engine is not None:
    _checkpointer = Pg8000CheckpointSaver(_pg_persistence.engine, owns_engine=False)
else:
    if _REQUIRE_PG:
        raise RuntimeError("MEDORA_REQUIRE_POSTGRES=true, but PostgreSQL checkpointer could not be initialized.")
    _checkpointer = create_persistent_checkpointer(
        CHECKPOINT_DB_PATH,
        postgres_url=None,
        require_postgres=False,
    )


def _sync_execution_to_pg(execution_id: str) -> bool:
    """Persist the latest execution record to Supabase public.ai_executions."""
    rec = _execution_store.get(execution_id)
    if rec is None or not _pg_persistence.is_configured:
        return False
    try:
        return _pg_persistence.upsert_execution(rec)
    except Exception:
        if _REQUIRE_PG:
            raise
        return False


def _persist_prediction_rows_to_pg(pred_resp: Dict[str, Any], is_stale: bool = False) -> int:
    """Persist real ML forecast response rows to Supabase public.ai_hospital_forecasts."""
    if not _pg_persistence.is_configured:
        return 0
    rows: List[Dict[str, Any]] = []
    for p in pred_resp.get("predictions") or []:
        rows.append(
            {
                "hospital_code": p["hospital_id"],
                "model_name": pred_resp["model_name"],
                "model_version": pred_resp["model_version"],
                "forecast_horizon_hours": pred_resp.get("forecast_horizon_hours", 3),
                "as_of_timestamp_utc": pred_resp["as_of_timestamp_utc"],
                "target_start_timestamp_utc": pred_resp.get("target_start_timestamp_utc"),
                "target_end_timestamp_utc": pred_resp.get("target_end_timestamp_utc"),
                "predicted_at_utc": pred_resp.get("predicted_at_utc"),
                "feature_hash": p["feature_hash"],
                "prediction_raw": p["prediction_raw"],
                "prediction_rounded": p["prediction_rounded"],
                "operational_capacity": p.get("operational_capacity"),
                "validation_status": p.get("validation_status", "VALID"),
                "is_stale": is_stale,
                "is_synthetic_data": True,
                "inputs_summary": p.get("inputs_summary"),
            }
        )
    try:
        return _pg_persistence.save_forecasts(rows)
    except Exception:
        if _REQUIRE_PG:
            raise
        return 0

_model_service = ModelService()
_adapter = MediFlowAIEngineAdapter(checkpointer=_checkpointer)
_execution_store = ExecutionStore()
_ws_manager = WebSocketManager()


@asynccontextmanager
async def _lifespan(_: FastAPI):
    _ws_manager.set_loop(asyncio.get_running_loop())
    # Eagerly load datasets and all 3 real Joblib XGBoost pipelines once at startup.
    _model_service.startup_load()
    _adapter._phase3_agent = _model_service.agent
    yield


app = FastAPI(
    title="MEDORA / MediFlow AI — Integrated AI Engine API",
    version="1.1.0",
    lifespan=_lifespan,
    description=(
        "FastAPI integration layer exposing Member 1's actual trained XGBoost models, "
        "Hospital Intelligence, Intelligent Dispatch, Resource Optimization (OR-Tools), "
        "LangGraph Orchestrator, Dynamic Replanning, and live WebSocket execution stream. "
        "SYNTHETIC DEMONSTRATION DATA ONLY — human approval is mandatory."
    ),
)

_DEFAULT_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
]
_extra_origins = [
    o.strip()
    for o in os.environ.get("CORS_ALLOW_ORIGINS", "").split(",")
    if o.strip()
]

app.add_middleware(
    GZipMiddleware,
    minimum_size=1024,
    compresslevel=5,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[*_DEFAULT_ORIGINS, *_extra_origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_rate_limiter = SlidingWindowRateLimiter(
    max_requests_per_minute=int(os.environ.get("RATE_LIMIT_PER_MIN", "180"))
)


@app.middleware("http")
async def _security_middleware(request: Request, call_next):
    path = request.url.path
    if request.method != "OPTIONS" and path not in (
        "/api/v1/health",
        "/api/v1/auth/config",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/google",
        "/api/v1/auth/logout",
        "/docs",
        "/openapi.json",
    ):
        client_ip = request.client.host if request.client else "unknown"
        if not _rate_limiter.allow(client_ip):
            resp = JSONResponse(
                status_code=429,
                content={"status": "ERROR", "message": "Too many requests. Please slow down."},
            )
            for k, v in security_headers_payload().items():
                resp.headers[k] = v
            return resp
        # Keep optional X-API-Key guard strictly for non-JWT / inter-service calls.
        auth_cfg = get_auth_config()
        has_bearer = (request.headers.get("authorization") or "").lower().startswith("bearer ")
        if not (auth_cfg.auth_required and has_bearer) and not verify_optional_api_key(request):
            resp = JSONResponse(
                status_code=401,
                content={"status": "ERROR", "message": "Unauthorized: invalid or missing API key."},
            )
            for k, v in security_headers_payload().items():
                resp.headers[k] = v
            return resp

    response = await call_next(request)
    for k, v in security_headers_payload().items():
        response.headers[k] = v
    return response


def _to_http_response(envelope: Any) -> JSONResponse:
    status_code = 200
    payload = envelope.model_dump(mode="json")
    if envelope.status == "ERROR" and envelope.error is not None:
        status_code = int(envelope.error.http_status)
        if payload.get("error") and payload["error"].get("message"):
            payload["error"]["message"] = sanitize_public_text(payload["error"]["message"])
    return JSONResponse(status_code=status_code, content=payload)


def _emit(
    execution_id: str,
    event_type: str,
    message: str,
    agent: Optional[str] = None,
    agent_status: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    evt = _execution_store.record_event(
        execution_id=execution_id,
        event_type=event_type,
        message=message,
        agent=agent,
        agent_status=agent_status,
        details=details,
    )
    _ws_manager.broadcast_threadsafe(evt)
    return evt


# Cache only the immutable pre-generated snapshot's own timestamp so requests for any
# other timestamp ALWAYS trigger real live XGBoost inference instead of stale JSON.
_SNAPSHOT_AS_OF_UTC: Optional[datetime] = None
if REPORT_JSON_PATH.is_file():
    try:
        _raw_ts = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8")).get("as_of_timestamp_utc")
        if isinstance(_raw_ts, str):
            _SNAPSHOT_AS_OF_UTC = datetime.fromisoformat(_raw_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        _SNAPSHOT_AS_OF_UTC = None


def _resolve_report_path(
    explicit_path: Optional[str],
    requested_ts: Optional[datetime],
    force_live: bool = False,
) -> Optional[str]:
    if force_live:
        return None
    if explicit_path is not None:
        return explicit_path
    if not REPORT_JSON_PATH.is_file():
        return None
    if requested_ts is not None and _SNAPSHOT_AS_OF_UTC is not None:
        if requested_ts.astimezone(timezone.utc) != _SNAPSHOT_AS_OF_UTC:
            return None
    return str(REPORT_JSON_PATH)


def _execution_hospital_codes(rec: Dict[str, Any]) -> List[str]:
    """Extract hospital codes referenced by an execution's recommendation/assignment."""
    res = rec.get("result") or {}
    codes: List[str] = []
    rec_hid = ((res.get("dispatch_recommendation") or {}).get("recommended_hospital") or {}).get("hospital_id")
    if rec_hid:
        codes.append(str(rec_hid).upper())
    assigns = (((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or [])
    for a in assigns:
        hid = a.get("assigned_hospital_id")
        if hid:
            codes.append(str(hid).upper())
    return list(dict.fromkeys(codes))


def _ensure_execution_read_scope(rec: Dict[str, Any], user: AuthenticatedUser) -> None:
    if user.role in (Role.ADMIN, Role.DISPATCH_OPERATOR):
        return
    if user.role == Role.HOSPITAL_ADMIN and is_hospital_admin_for(user, _execution_hospital_codes(rec)):
        return
    raise HTTPException(status_code=403, detail="You do not have permission to access this record.")


def _universal_approval_enabled() -> bool:
    return os.environ.get("MEDORA_ALLOW_ALL_AUTHENTICATED_APPROVALS", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _ensure_execution_hospital_action_scope(rec: Dict[str, Any], user: AuthenticatedUser) -> None:
    if _universal_approval_enabled():
        return
    if user.role in (Role.ADMIN, Role.DISPATCH_OPERATOR):
        return
    if user.role == Role.HOSPITAL_ADMIN and is_hospital_admin_for(user, _execution_hospital_codes(rec)):
        return
    raise HTTPException(status_code=403, detail="You can only act on requests assigned to your hospital.")


def _require_approval_actor(current_user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    """Authorize approval/rejection while always requiring authentication and audit identity.

    When MEDORA_ALLOW_ALL_AUTHENTICATED_APPROVALS=true (default prototype policy),
    any authenticated user can participate in the shared approval workflow without
    receiving ADMIN privileges. Sensitive admin/hospital endpoints stay strictly restricted.
    """
    if _universal_approval_enabled():
        return current_user
    if current_user.role in (Role.ADMIN, Role.HOSPITAL_ADMIN, Role.DISPATCH_OPERATOR):
        return current_user
    raise HTTPException(status_code=403, detail="You do not have permission to perform this action.")


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket) -> None:
    user = await authenticate_websocket(ws)
    if user is None:
        return
    await _ws_manager.connect(ws)
    try:
        await ws.send_json(
            {
                "event_type": "connected",
                "message": "Connected to MEDORA live execution stream.",
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "models_status": _model_service.get_models_status()["status"],
                "role": user.role.value,
            }
        )
        while True:
            # Keep connection alive; ignore ping text frames cleanly.
            await ws.receive_text()
    except WebSocketDisconnect:
        _ws_manager.disconnect(ws)
    except Exception:
        _ws_manager.disconnect(ws)


@app.get("/api/v1/health")
def health(x_correlation_id: Optional[str] = Header(default=None)) -> JSONResponse:
    return _to_http_response(_adapter.health_check(correlation_id=x_correlation_id))


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class GoogleLoginRequest(BaseModel):
    credential: str = Field(min_length=10, max_length=8192)


def _issue_session_response(user: AuthenticatedUser, cfg: Any, status_code: int = 200) -> JSONResponse:
    access_token, expires_in = create_medora_access_token(user, cfg)
    resp = JSONResponse(
        status_code=status_code,
        content={
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "user": user.to_public_dict(),
        },
    )
    set_session_cookie(resp, access_token, expires_in, cfg)
    return resp


@app.get("/api/v1/auth/config")
def auth_config_endpoint() -> JSONResponse:
    cfg_pub = dict(public_auth_status())
    cfg_pub["universal_approval_enabled"] = _universal_approval_enabled()
    return JSONResponse(status_code=200, content=cfg_pub)


@app.post("/api/v1/auth/register", status_code=201)
def register_endpoint(body: RegisterRequest) -> JSONResponse:
    """Register a new user in public.users with Argon2id hash & default VIEWER role."""
    if body.password != body.confirm_password:
        raise HTTPException(status_code=422, detail="Passwords do not match.")
    cfg = get_auth_config()
    if not cfg.jwt_secret_key:
        raise HTTPException(status_code=503, detail="Authentication signing is not configured on the server.")
    user = register_local_user(body.full_name, body.email, body.password)
    return _issue_session_response(user, cfg, status_code=201)


@app.post("/api/v1/auth/login")
def login_endpoint(body: LoginRequest) -> JSONResponse:
    """Authenticate an email/password user against Argon2id hash in public.users."""
    cfg = get_auth_config()
    if not cfg.jwt_secret_key:
        raise HTTPException(status_code=503, detail="Authentication signing is not configured on the server.")
    user = authenticate_local_user(body.email, body.password)
    return _issue_session_response(user, cfg, status_code=200)


@app.post("/api/v1/auth/google")
def google_login_endpoint(body: GoogleLoginRequest) -> JSONResponse:
    """Verify a Google Identity Services ID token, upsert user in DB, issue MEDORA JWT + HttpOnly cookie."""
    cfg = get_auth_config()
    google_claims = verify_google_id_token(body.credential, cfg)
    user = upsert_google_user(google_claims)
    return _issue_session_response(user, cfg, status_code=200)


@app.post("/api/v1/auth/logout")
def logout_endpoint() -> JSONResponse:
    cfg = get_auth_config()
    resp = JSONResponse(status_code=200, content={"status": "OK", "message": "Signed out."})
    clear_session_cookie(resp, cfg)
    return resp


@app.get("/api/v1/auth/me")
def auth_me_endpoint(current_user: AuthenticatedUser = Depends(get_current_user)) -> JSONResponse:
    return JSONResponse(status_code=200, content=current_user.to_public_dict())


# ---------------------------------------------------------------------------
# Admin-Only User Management & Role Assignment APIs
# ---------------------------------------------------------------------------

class AdminRoleUpdateBody(BaseModel):
    role: str = Field(min_length=1, max_length=32)
    hospital_code: Optional[str] = Field(default=None, max_length=32)


class AdminStatusUpdateBody(BaseModel):
    is_active: bool


@app.get("/api/v1/admin/users")
def admin_list_users_endpoint(
    search: Optional[str] = Query(default=None, max_length=120),
    role: Optional[str] = Query(default=None, max_length=32),
    is_active: Optional[bool] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    _ = current_user
    data = list_db_users(
        search=search,
        role_filter=role,
        is_active_filter=is_active,
        limit=limit,
        offset=offset,
    )
    return JSONResponse(status_code=200, content=data)


@app.patch("/api/v1/admin/users/{user_id}/role")
def admin_update_user_role_endpoint(
    user_id: str,
    body: AdminRoleUpdateBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    updated = admin_update_user_role(
        target_user_id=user_id,
        new_role=body.role,
        actor=current_user,
        hospital_code=body.hospital_code,
    )
    return JSONResponse(status_code=200, content={"status": "OK", "user": updated})


@app.patch("/api/v1/admin/users/{user_id}/status")
def admin_update_user_status_endpoint(
    user_id: str,
    body: AdminStatusUpdateBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    updated = admin_update_user_status(
        target_user_id=user_id,
        is_active=body.is_active,
        actor=current_user,
    )
    return JSONResponse(status_code=200, content={"status": "OK", "user": updated})


@app.get("/api/v1/ai/models/status")
def models_status(current_user: AuthenticatedUser = Depends(get_current_user)) -> JSONResponse:
    _ = current_user
    status_payload = dict(_model_service.get_models_status())
    status_payload["experimental_synthetic_trained"] = True
    status_payload["forecast_used_as_capacity"] = False
    status_payload["dataset_mismatch_with_pg_hospitals"] = True
    status_payload["ml_note"] = (
        "Existing 3 XGBoost models were trained on synthetic CSV hospital records (Lucknow/Surat/Jaipur cohort) "
        "which differ from Supabase public.hospitals (Bengaluru/Mumbai/Delhi/Hyderabad/Chennai cohort). "
        "Forecasts are experimental advisory outputs only and never substitute for confirmed capacity."
    )
    return JSONResponse(status_code=200, content=status_payload)


@app.get("/api/v1/db/provenance")
def db_provenance_endpoint(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    csv_sample: List[Dict[str, Any]] = []
    try:
        rep = _get_current_report_with_overrides()
        for h in (rep.get("hospitals") or [])[:5]:
            p = h.get("profile") or {}
            csv_sample.append({
                "hospital_id": p.get("hospital_id"),
                "hospital_name": p.get("hospital_name"),
                "city": p.get("city"),
            })
    except Exception:
        pass
    return JSONResponse(status_code=200, content=_pg_persistence.get_db_data_provenance(csv_sample))


@app.get("/api/v1/db/hospitals")
def db_hospitals_endpoint(
    city: Optional[str] = Query(default=None),
    operational_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    if not _pg_persistence.is_configured:
        return JSONResponse(status_code=503, content={"status": "ERROR", "message": "Supabase PostgreSQL is not configured."})
    items = _pg_persistence.list_db_hospitals(city=city, operational_status=operational_status, limit=limit)
    return JSONResponse(
        status_code=200,
        content={
            "source": "supabase_postgresql",
            "is_live_real_world_data": False,
            "data_classification": "seeded_synthetic_prototype",
            "total": len(items),
            "items": items,
        },
    )


@app.get("/api/v1/db/emergencies")
def db_emergencies_endpoint(
    emergency_status: Optional[str] = Query(default=None, alias="status"),
    severity: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    if not _pg_persistence.is_configured:
        return JSONResponse(status_code=503, content={"status": "ERROR", "message": "Supabase PostgreSQL is not configured."})
    items = _pg_persistence.list_db_emergencies(status=emergency_status, severity=severity, limit=limit)
    return JSONResponse(
        status_code=200,
        content={
            "source": "supabase_postgresql",
            "is_live_real_world_data": False,
            "data_classification": "seeded_synthetic_prototype",
            "total": len(items),
            "items": items,
        },
    )


@app.get("/api/v1/ai/agents/status")
def agents_status(current_user: AuthenticatedUser = Depends(get_current_user)) -> JSONResponse:
    return JSONResponse(status_code=200, content=_execution_store.get_agents_status())


@app.get("/api/v1/ai/executions")
def list_executions(
    limit: int = Query(default=20, ge=1, le=100),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _execution_store.list_recent(limit=limit)
    return JSONResponse(
        status_code=200,
        content={"items": items},
    )


@app.get("/api/v1/ai/execution/{execution_id}")
def get_execution(
    execution_id: str,
    include_raw: bool = Query(default=True, description="Set false for fast slim projection without full raw payloads."),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    rec = _execution_store.get(execution_id, include_raw=include_raw)
    if rec is None:
        return JSONResponse(
            status_code=404,
            content={"status": "ERROR", "message": "Execution record not found."},
        )
    return JSONResponse(status_code=200, content=rec)


@app.get("/api/v1/ai/execution/{execution_id}/agents/{agent_id}")
def get_execution_agent(
    execution_id: str,
    agent_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    base = _execution_store.get(execution_id)
    if base is None:
        return JSONResponse(
            status_code=404,
            content={"status": "ERROR", "message": "Execution record not found."},
        )
    rec = _execution_store.get_agent_record(execution_id, agent_id)
    if rec is None:
        return JSONResponse(
            status_code=404,
            content={"status": "ERROR", "message": "Execution record not found."},
        )
    return JSONResponse(status_code=200, content=rec)


# ---------------------------------------------------------------------------
# Multi-Agent Orchestrator & Human Approval Gate REST APIs
# ---------------------------------------------------------------------------

class ApprovalActionBody(BaseModel):
    reviewer_id: Optional[str] = Field(default=None, max_length=128)
    reason: str = Field(default="", max_length=2000)
    authority: Optional[str] = Field(default=None, max_length=200)
    approved_emergency_ids: List[str] = Field(default_factory=list)


def _validate_reviewer(reviewer_id: str) -> str:
    from resource_optimization_engine.escalation import _validate_human_reviewer_id

    return _validate_human_reviewer_id(reviewer_id)


def _authoritative_reviewer_id(body_reviewer_id: Optional[str], user: AuthenticatedUser) -> str:
    """Never trust frontend-supplied reviewer_id when authentication is active."""
    if user.auth_source != "local_dev_unauthenticated":
        return user.reviewer_identity
    return _validate_reviewer(body_reviewer_id or user.reviewer_identity)


@app.get("/api/v1/ai/workflows/{execution_id}")
def get_workflow_overview(
    execution_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Workflow record not found."})
    res = rec.get("result") or {}
    return JSONResponse(
        status_code=200,
        content={
            "execution_id": rec["execution_id"],
            "emergency_id": rec["emergency_id"],
            "workflow_id": rec["workflow_id"],
            "status": rec["status"],
            "approval_status": rec.get("approval_status", "pending"),
            "created_at_utc": rec["created_at_utc"],
            "updated_at_utc": rec["updated_at_utc"],
            "completed_at_utc": rec.get("completed_at_utc"),
            "total_duration_ms": rec.get("total_duration_ms"),
            "agent_statuses": rec.get("agent_statuses", {}),
            "transitions": rec.get("transitions", []),
            "decision_history": rec.get("decision_history", []),
            "langgraph_workflow": res.get("langgraph_workflow"),
            "recommended_hospital_id": ((res.get("dispatch_recommendation") or {}).get("recommended_hospital") or {}).get("hospital_id"),
            "assigned_hospital_id": (
                (((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or [{}])[0].get("assigned_hospital_id")
                if (((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments"))
                else None
            ),
            "solver_status": (((res.get("optimization_result") or {}).get("optimization_result") or {}).get("solver_status")),
            "previous_execution_id": res.get("previous_execution_id"),
            "excluded_hospital_ids": res.get("excluded_hospital_ids", []),
            "can_cancel": rec.get("approval_status") == "pending" and rec.get("status") == "awaiting_human_approval",
            "can_resume": rec.get("approval_status") == "pending" and rec.get("status") == "awaiting_human_approval",
        },
    )


@app.get("/api/v1/ai/workflows/{execution_id}/events")
def get_workflow_events(
    execution_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Workflow record not found."})
    return JSONResponse(
        status_code=200,
        content={
            "execution_id": execution_id,
            "events": rec.get("timeline", []),
            "transitions": rec.get("transitions", []),
        },
    )


@app.get("/api/v1/ai/approvals/pending")
def get_pending_approvals(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _execution_store.list_pending_approvals()
    return JSONResponse(status_code=200, content={"items": items})


def _build_enriched_hospital_comparison(
    ranked_items: List[Dict[str, Any]],
    hi_report: Any,
    *,
    execution_id: str,
    emergency_id: str,
    hi_deltas: Optional[Dict[str, Dict[str, Any]]] = None,
    predicted_at_utc: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Join each ranked hospital strictly by its own hospital_id (never reuses recommended hospital data)."""
    hosp_by_id = {h.profile.hospital_id: h for h in hi_report.hospitals}
    deltas = hi_deltas or {}
    out: List[Dict[str, Any]] = []
    for item in ranked_items:
        hid = str(item.get("hospital_id") or "")
        hr = hosp_by_id.get(hid)
        delta = deltas.get(hid) or {}
        if hr is not None:
            obs = hr.observed_dispatchable_resources
            prof = hr.profile
            fc = hr.forecast_t_plus_3h
            op_gen = int(prof.operational_general_beds)
            op_icu = int(prof.operational_icu_beds)
            occ_gen = int(obs.current_occupied_general_beds)
            occ_icu = int(obs.current_occupied_icu_beds)
            avail_gen = int(obs.available_general_beds)
            avail_icu = int(obs.available_icu_beds)
            pred_gen = round(float(fc.predicted_occupied_general_beds_raw), 2)
            pred_icu = round(float(fc.predicted_occupied_icu_beds_raw), 2)
            pred_er = round(float(fc.predicted_emergency_arrivals_next_3h_raw), 2)
            out.append({
                "execution_id": execution_id,
                "emergency_id": emergency_id,
                "rank": item.get("rank"),
                "hospital_id": hid,
                "hospital_name": prof.hospital_name,
                "city": prof.city,
                "operating_status": hr.dispatch_assessment.operating_status,
                "operational_status": hr.dispatch_assessment.operating_status,
                "dispatch_eligible": bool(hr.dispatch_assessment.dispatch_eligible),
                "distance_km": item.get("distance_km"),
                "compatibility_status": item.get("compatibility_status"),
                "total_score": item.get("total_score"),
                "ranking_explanation": item.get("ranking_explanation"),
                # Hospital-specific observed / confirmed capacity & occupancy (never reused across hospitals)
                "total_general_beds": int(prof.general_bed_capacity),
                "operational_general_beds": op_gen,
                "occupied_general_beds": occ_gen,
                "current_occupied_general_beds": occ_gen,
                "available_general_beds": avail_gen,
                "total_icu_beds": int(prof.icu_bed_capacity),
                "operational_icu_beds": op_icu,
                "occupied_icu_beds": occ_icu,
                "current_occupied_icu_beds": occ_icu,
                "available_icu_beds": avail_icu,
                "available_ventilators": int(obs.available_ventilators),
                # Independent hospital-specific ML forecasts (+3h advisory)
                "predicted_occupied_general_beds": pred_gen,
                "predicted_occupied_icu_beds": pred_icu,
                "predicted_emergency_demand_3h": pred_er,
                "advisory_surge_risk": str(fc.advisory_surge_risk_indicator),
                "forecast_as_of_utc": hi_report.as_of_timestamp_utc.isoformat(),
                "forecast_predicted_at_utc": predicted_at_utc,
                "feature_hash": delta.get("feature_hash"),
                "override_applied": bool(delta.get("override_applied")),
                # Calculated advisory future availability (strictly separate from confirmed beds)
                "estimated_future_available_general_beds": max(0, op_gen - int(round(pred_gen))),
                "estimated_future_available_icu_beds": max(0, op_icu - int(round(pred_icu))),
                "is_confirmed_availability": False,
                "is_forecast_advisory": True,
            })
        else:
            out.append({**item, "execution_id": execution_id, "emergency_id": emergency_id, "data_unavailable": True})
    return out


@app.get("/api/v1/ai/approvals/{execution_id}")
def get_approval_detail(
    execution_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Execution record not found."})
    res = rec.get("result") or {}
    disp = res.get("dispatch_recommendation") or {}
    top = disp.get("recommended_hospital")
    alts = disp.get("alternative_hospitals") or []
    ranked_items = ([top] if isinstance(top, dict) else []) + [a for a in alts if isinstance(a, dict)]
    enriched = res.get("hospital_comparison_enriched")
    has_full_cols = (
        isinstance(enriched, list)
        and bool(enriched)
        and all(
            isinstance(r, dict) and r.get("total_general_beds") is not None and r.get("occupied_general_beds") is not None
            for r in enriched
        )
    )
    if has_full_cols:
        comparison = enriched
        comparison_source = "EXECUTION_LIVE_SNAPSHOT"
    elif ranked_items:
        # Hydrate older stored executions per hospital_id from the exact as_of snapshot + live overrides.
        # Never falls back to recommended hospital's bed values for other rows!
        try:
            from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

            as_of_iso = res.get("as_of_timestamp_utc")
            live_ov = _execution_store.get_hospital_overrides()
            raw_snap, snap_meta = _model_service.generate_live_snapshot_with_meta(
                as_of_timestamp_utc=as_of_iso,
                max_resource_staleness_minutes=0,
                hospital_overrides=live_ov,
            )
            hydrated_dict = _apply_hospital_overrides(raw_snap.model_dump(mode="json"))
            hydrated_report = HospitalIntelligenceReport.model_validate(hydrated_dict)
            comparison = _build_enriched_hospital_comparison(
                ranked_items,
                hydrated_report,
                execution_id=rec["execution_id"],
                emergency_id=rec["emergency_id"],
                hi_deltas=snap_meta.get("prediction_deltas"),
                predicted_at_utc=snap_meta.get("predicted_at_utc"),
            )
            comparison_source = "LIVE_HYDRATED_FROM_EXECUTION_AS_OF"
        except Exception:
            comparison = ranked_items
            comparison_source = "LEGACY_DISPATCH_SUMMARY"
    else:
        comparison = []
        comparison_source = "NO_RANKED_HOSPITALS"
    lg = res.get("langgraph_workflow") or {}
    hap = lg.get("human_approval_payload") or {}
    assignable = hap.get("assignable_emergency_ids") or []
    return JSONResponse(
        status_code=200,
        content={
            "execution_id": rec["execution_id"],
            "workflow_id": rec["workflow_id"],
            "emergency_id": rec["emergency_id"],
            "approval_status": rec.get("approval_status", "pending"),
            "workflow_status": rec["status"],
            "as_of_timestamp_utc": res.get("as_of_timestamp_utc"),
            "inference_metadata": res.get("inference_metadata"),
            "emergency_assessment": res.get("emergency_assessment"),
            "ml_predictions_focus_hospital": res.get("ml_predictions_focus_hospital"),
            "ml_model_versions": res.get("ml_model_versions"),
            "recommended_hospital": top,
            "hospital_comparison": comparison,
            "hospital_comparison_source": comparison_source,
            "dynamic_replanning_evaluation": res.get("dynamic_replanning_evaluation"),
            "rejected_count": len(disp.get("rejected_hospitals") or []),
            "recommendation_explanation": disp.get("recommendation_explanation"),
            "assignable_emergency_ids": assignable,
            "can_approve": rec.get("approval_status") == "pending" and len(assignable) > 0,
            "decision_history": rec.get("decision_history", []),
            "requires_human_approval": True,
            "automatic_dispatch_performed": False,
        },
    )


_approval_locks_guard = threading.Lock()
_approval_locks: Dict[str, threading.Lock] = {}


def _get_approval_lock(execution_id: str) -> threading.Lock:
    with _approval_locks_guard:
        lock = _approval_locks.get(execution_id)
        if lock is None:
            lock = threading.Lock()
            _approval_locks[execution_id] = lock
        return lock


def _apply_approval_decision(
    execution_id: str,
    action: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser,
) -> JSONResponse:
    lock = _get_approval_lock(execution_id)
    if not lock.acquire(blocking=False):
        return JSONResponse(
            status_code=409,
            content={
                "status": "ERROR",
                "code": "CONCURRENT_DECISION_IN_PROGRESS",
                "message": "Another staff member is currently processing a decision for this case. Please wait and refresh.",
            },
        )
    try:
        return _apply_approval_decision_locked(execution_id, action, body, current_user)
    finally:
        lock.release()


def _apply_approval_decision_locked(
    execution_id: str,
    action: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser,
) -> JSONResponse:
    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Execution record not found."})
    _ensure_execution_hospital_action_scope(rec, current_user)

    # Duplicate decision prevention (persisted in SQLite across restarts).
    if rec.get("approval_status") != "pending":
        return JSONResponse(
            status_code=409,
            content={
                "status": "ERROR",
                "code": "DUPLICATE_DECISION",
                "message": f"Approval decision already recorded ({rec.get('approval_status')}). Duplicate requests are blocked.",
            },
        )

    try:
        clean_reviewer = _authoritative_reviewer_id(body.reviewer_id, current_user)
    except Exception as exc:
        return JSONResponse(status_code=403, content={"status": "ERROR", "code": "UNAUTHORIZED_REVIEWER", "message": str(exc)})

    reason = body.reason.strip()
    if action in ("reject", "escalate") and not reason:
        return JSONResponse(
            status_code=422,
            content={"status": "ERROR", "message": f"A non-empty reason is required to {action}."},
        )
    if action == "escalate" and not (body.authority or "").strip():
        return JSONResponse(
            status_code=422,
            content={"status": "ERROR", "message": "Designated authority is required for external escalation."},
        )

    res = rec.get("result") or {}
    wf_id = rec["workflow_id"]
    now_iso = datetime.now(timezone.utc).isoformat()
    lg = res.get("langgraph_workflow") or {}
    hap = lg.get("human_approval_payload") or {}
    assignable = hap.get("assignable_emergency_ids") or []

    if action == "approve" and not assignable:
        return JSONResponse(
            status_code=422,
            content={
                "status": "ERROR",
                "message": "Cannot approve 0 assignable CP-SAT proposals. Run in Linux/Colab/Docker for real OR-Tools assignments, or Reject / Escalate External.",
            },
        )

    # Re-verify LIVE confirmed hospital capacity and atomically reserve 1 bed (+ ventilator if required)
    # BEFORE resuming the workflow or committing approval. Prevents overbooking / double allocation.
    reservation: Optional[Dict[str, Any]] = None
    if action == "approve":
        opt_assigns = (
            ((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or []
        )
        matched_assign = next(
            (a for a in opt_assigns if isinstance(a, dict) and str(a.get("emergency_id") or "") == str(rec.get("emergency_id") or "")),
            None,
        )
        disp_top = (res.get("dispatch_recommendation") or {}).get("recommended_hospital")
        target_hid = str(
            (matched_assign or {}).get("assigned_hospital_id")
            or (disp_top or {}).get("hospital_id")
            or ""
        ).strip().upper()
        if not target_hid:
            return JSONResponse(
                status_code=422,
                content={"status": "ERROR", "code": "NO_TARGET_HOSPITAL", "message": "No target hospital found to verify capacity for approval."},
            )
        try:
            live_report = _get_current_report_with_overrides()
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={"status": "ERROR", "code": "CAPACITY_CHECK_UNAVAILABLE", "message": f"Unable to verify live hospital capacity: {sanitize_public_text(str(exc))}"},
            )
        base_hosp = next(
            (h for h in (live_report.get("hospitals") or []) if str((h.get("profile") or {}).get("hospital_id") or "").upper() == target_hid),
            None,
        )
        if base_hosp is None:
            return JSONResponse(
                status_code=404,
                content={"status": "ERROR", "code": "HOSPITAL_NOT_FOUND", "message": f"Recommended hospital '{target_hid}' not found in hospital registry."},
            )
        emg_assess = res.get("emergency_assessment") or {}
        # Re-verify hospital operational status & medical specialty compatibility on LIVE record.
        live_status = str(((base_hosp.get("dispatch_assessment") or {}).get("operating_status")) or "")
        if live_status == "Completely Unavailable":
            return JSONResponse(
                status_code=409,
                content={
                    "status": "ERROR",
                    "code": "HOSPITAL_UNAVAILABLE",
                    "message": f"Recommended hospital '{target_hid}' is currently unavailable. Please reject or find another hospital.",
                },
            )
        req_spec = str(emg_assess.get("required_specialty") or "").strip().lower()
        live_specs = (base_hosp.get("profile") or {}).get("specialties")
        if req_spec and isinstance(live_specs, dict):
            spec_key = f"offers_{req_spec}" if not req_spec.startswith("offers_") else req_spec
            if spec_key in live_specs and not bool(live_specs[spec_key]):
                return JSONResponse(
                    status_code=409,
                    content={
                        "status": "ERROR",
                        "code": "SPECIALTY_INCOMPATIBLE",
                        "message": f"Hospital '{target_hid}' does not currently offer required specialty '{req_spec}'. Please select another hospital.",
                    },
                )
        ok_res, res_payload = _execution_store.reserve_hospital_capacity_atomic(
            hospital_id=target_hid,
            base_hospital_record=base_hosp,
            required_bed_type=str(emg_assess.get("required_bed_type") or "general"),
            requires_icu=bool(emg_assess.get("requires_icu")),
            requires_ventilator=bool(emg_assess.get("requires_ventilator")),
            emergency_id=str(rec.get("emergency_id")),
            execution_id=execution_id,
            reviewer_id=clean_reviewer,
        )
        if not ok_res:
            _emit(
                execution_id,
                "approval_blocked_capacity",
                f"Approval blocked for {target_hid}: {res_payload.get('message')}",
                "human_approval_gate",
                "awaiting_human_approval",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "status": "ERROR",
                    "code": res_payload.get("code", "CAPACITY_NO_LONGER_AVAILABLE"),
                    "message": res_payload.get("message", "Hospital capacity is no longer available."),
                    "details": res_payload,
                },
            )
        reservation = res_payload

    decision_map = {
        "approve": ("APPROVED", "approved", "approved_for_manual_dispatch"),
        "reject": ("REJECTED", "rejected", "rejected_by_human_reviewer"),
        "escalate": ("ESCALATED_EXTERNAL", "escalated_external", "escalated_external"),
    }
    lg_decision, approval_status, wf_status = decision_map[action]
    approved_ids = (body.approved_emergency_ids or assignable) if action == "approve" else []
    note = reason or (f"Approved by {clean_reviewer}" if action == "approve" else f"Escalated to {body.authority}")

    # On rejection, surface real next-best alternative hospital from Phase 4 rankings (never auto-assign!).
    next_alt = None
    if action == "reject":
        alts = ((res.get("dispatch_recommendation") or {}).get("alternative_hospitals") or [])
        next_alt = alts[0] if alts else None

    if reservation is not None:
        _model_service.invalidate_cache()

    # STEP B: Persist the validated human decision FIRST with resume_pending status so
    # a transient orchestration/checkpoint error never discards the reviewer's saved decision.
    decided_at_dt = datetime.now(timezone.utc)
    entry = {
        "action": action,
        "decision": lg_decision,
        "reviewer_id": clean_reviewer,
        "reason": note,
        "authority": (body.authority or "").strip() or None,
        "approved_emergency_ids": approved_ids,
        "next_alternative_hospital": next_alt,
        "decided_at_utc": now_iso,
        "langgraph_status": None,
        "workflow_resume_status": "resume_pending",
        "bed_reserved": reservation is not None,
        "allocation_id": reservation.get("allocation_id") if reservation else None,
        "reservation_details": reservation,
        "external_hospital_contacted": False,
        "external_integration_status": "manual_action_required" if action == "escalate" else None,
        "automatic_dispatch_performed": False,
    }
    updated_rec = _execution_store.record_decision(
        execution_id,
        approval_status,
        entry,
        f"{approval_status}_resume_pending",
        workflow_resume_status="resume_pending",
        workflow_resume_error=None,
    )
    _execution_store.set_agent_record(
        execution_id,
        "human_approval_gate",
        status="completed" if action == "approve" else ("rejected" if action == "reject" else "escalated_external"),
        input_data={"workflow_id": wf_id, "assignable_emergency_ids": assignable, "reviewer_id": clean_reviewer},
        processing_details={
            "action": action,
            "decision": lg_decision,
            "reviewer_id": clean_reviewer,
            "requires_human_approval": True,
            "bed_reserved": reservation is not None,
            "allocation_id": reservation.get("allocation_id") if reservation else None,
            "workflow_resume_status": "resume_pending",
            "automatic_dispatch_performed": False,
        },
        output_data=entry,
        completed_at=now_iso,
    )
    _execution_store.update_emergency(
        rec["emergency_id"],
        status=approval_status,
        bed_reserved=reservation is not None,
        allocation_id=reservation.get("allocation_id") if reservation else None,
        assigned_hospital_id=reservation.get("hospital_id") if reservation else None,
    )

    # STEP C: Resume the REAL paused LangGraph workflow without restarting from scratch.
    t_resume = time.perf_counter()
    resume_err_msg: Optional[str] = None
    lg_status_out: Optional[str] = None
    try:
        from mediflow_orchestrator.state import HumanApprovalDecision, HumanApprovalDecisionType

        resume_env = _adapter.resume_orchestrated_workflow(
            WorkflowResumeApprovalRequest(
                workflow_id=wf_id,
                decision=HumanApprovalDecision(
                    reviewer_id=clean_reviewer,
                    decision=HumanApprovalDecisionType(lg_decision),
                    approved_emergency_ids=approved_ids,
                    reviewer_note=note,
                    decided_at_utc=decided_at_dt,
                ),
            )
        )
        resume_ms = round((time.perf_counter() - t_resume) * 1000.0, 2)
        if resume_env.status == "ERROR":
            err_detail = resume_env.error.message if resume_env.error else "Coordination resume failed."
            err_code = resume_env.error.code.value if resume_env.error and hasattr(resume_env.error.code, "value") else "RESUME_FAILED"
            logger.error(
                "Approval saved for %s (%s) but LangGraph resume failed (%s) in %.2f ms: %s",
                execution_id, wf_id, err_code, resume_ms, err_detail,
            )
            resume_err_msg = sanitize_public_text(err_detail)
        elif resume_env.status == "INTERRUPTED" or (resume_env.data and resume_env.data.interrupted_for_human_approval):
            logger.warning(
                "Approval saved for %s (%s) but LangGraph remained INTERRUPTED after %.2f ms.",
                execution_id, wf_id, resume_ms,
            )
            resume_err_msg = "Workflow remained paused awaiting approval checkpoint completion."
        else:
            lg_status_out = resume_env.data.pipeline_status if resume_env.data else wf_status
            logger.info(
                "Approval saved and LangGraph resumed for %s (%s) -> %s in %.2f ms.",
                execution_id, wf_id, lg_status_out, resume_ms,
            )
    except Exception as exc:
        resume_ms = round((time.perf_counter() - t_resume) * 1000.0, 2)
        logger.exception(
            "Approval saved for %s (%s) but resume raised exception after %.2f ms",
            execution_id, wf_id, resume_ms,
        )
        resume_err_msg = sanitize_public_text(f"{type(exc).__name__}: {exc}")

    # Handle honest REASSESSMENT_REQUIRED returned by freshness guard inside LangGraph.
    if lg_status_out == "REASSESSMENT_REQUIRED":
        if reservation is not None:
            _execution_store.release_hospital_reservation(reservation)
            _model_service.invalidate_cache()
        _execution_store.update_resume_status(
            execution_id,
            workflow_status="reassessment_required",
            workflow_resume_status="resumed",
            workflow_resume_error="Approval pause window expired; fresh hospital assessment required.",
            langgraph_status=lg_status_out,
        )
        _execution_store.mark_execution_needs_reassessment(
            execution_id,
            "Approval window expired before completion. Please refresh coordination and confirm open beds.",
            str((reservation or {}).get("hospital_id") or ""),
        )
        _execution_store.update_emergency(
            rec["emergency_id"],
            status="registered",
            bed_reserved=False,
            allocation_id=None,
            assigned_hospital_id=None,
        )
        _sync_execution_to_pg(execution_id)
        return JSONResponse(
            status_code=409,
            content={
                "status": "ERROR",
                "code": "REASSESSMENT_REQUIRED",
                "approval_saved": True,
                "workflow_resume_status": "reassessment_required",
                "message": "Hospital information is too old to confirm this assignment. Please run coordination again to check current open beds.",
            },
        )

    if resume_err_msg is not None:
        updated_rec = _execution_store.update_resume_status(
            execution_id,
            workflow_status=f"{approval_status}_resume_failed",
            workflow_resume_status="resume_failed",
            workflow_resume_error=resume_err_msg,
        )
        _execution_store.set_agent_record(
            execution_id,
            "multi_agent_orchestrator",
            status="failed",
            processing_details={
                "workflow_id": wf_id,
                "workflow_resume_status": "resume_failed",
                "resumed_after_approval": False,
                "retry_endpoint": f"/api/v1/ai/workflows/{execution_id}/resume-retry",
            },
            error=resume_err_msg,
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        _sync_execution_to_pg(execution_id)
        _emit(
            execution_id,
            "workflow_resume_failed",
            f"Decision ({lg_decision}) was saved, but coordination needs a retry to finish.",
            "multi_agent_orchestrator",
            "failed",
        )
        entry["workflow_resume_status"] = "resume_failed"
        return JSONResponse(
            status_code=200,
            content={
                "status": "PARTIAL_OK",
                "approval_saved": True,
                "workflow_resume_status": "resume_failed",
                "workflow_resume_error": resume_err_msg,
                "retry_endpoint": f"/api/v1/ai/workflows/{execution_id}/resume-retry",
                "message": "Your decision was saved, but the coordination step needs a quick retry to finish.",
                "decision": entry,
                "workflow": updated_rec,
            },
        )

    entry["langgraph_status"] = lg_status_out
    entry["workflow_resume_status"] = "resumed"
    updated_rec = _execution_store.update_resume_status(
        execution_id,
        workflow_status=wf_status,
        workflow_resume_status="resumed",
        workflow_resume_error=None,
        langgraph_status=lg_status_out,
    )
    _execution_store.set_agent_record(
        execution_id,
        "multi_agent_orchestrator",
        status="completed" if action == "approve" else wf_status,
        processing_details={
            "workflow_id": wf_id,
            "langgraph_status": lg_status_out,
            "workflow_resume_status": "resumed",
            "resumed_after_approval": True,
        },
        completed_at=now_iso,
    )
    if action == "reject":
        _execution_store.set_agent_record(
            execution_id,
            "dynamic_replanning",
            status="completed",
            processing_details={
                "triggered_by": "human_rejection",
                "reviewer_id": clean_reviewer,
                "automatic_dispatch_performed": False,
            },
            output_data={
                "status": "REPLANNING_TRIGGERED_ALTERNATIVE_READY" if next_alt else "NO_ALTERNATIVE_AVAILABLE",
                "reason": (
                    f"Human reviewer rejected the primary recommendation. Next suitable hospital: {next_alt.get('hospital_id')}."
                    if isinstance(next_alt, dict)
                    else "Human reviewer rejected the primary recommendation. No alternative hospital meets all requirements."
                ),
                "backup_hospital": next_alt,
                "requires_human_approval": True,
                "automatic_dispatch_performed": False,
            },
            completed_at=now_iso,
        )
    _sync_execution_to_pg(execution_id)
    _emit(
        execution_id,
        f"approval_{action}",
        f"Human reviewer {clean_reviewer} marked {lg_decision}"
        + (f" (next alternative: {next_alt.get('hospital_id')})" if isinstance(next_alt, dict) else "."),
        "dynamic_replanning" if action == "reject" else None,
        "completed" if action == "reject" else None,
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "approval_saved": True,
            "workflow_resume_status": "resumed",
            "decision": entry,
            "workflow": updated_rec,
        },
    )


@app.post("/api/v1/ai/workflows/{execution_id}/resume-retry")
def retry_workflow_resume_endpoint(
    execution_id: str,
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    """Safely retry resuming a paused workflow using the ALREADY SAVED decision (no duplicate approval)."""
    lock = _get_approval_lock(execution_id)
    if not lock.acquire(blocking=False):
        return JSONResponse(status_code=409, content={"status": "ERROR", "code": "CONCURRENT_DECISION_IN_PROGRESS", "message": "Resume retry already in progress."})
    try:
        rec = _execution_store.get(execution_id)
        if rec is None:
            return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Execution record not found."})
        _ensure_execution_hospital_action_scope(rec, current_user)
        decisions = rec.get("decision_history") or []
        if not decisions:
            return JSONResponse(status_code=422, content={"status": "ERROR", "message": "No saved approval decision found to retry."})
        if rec.get("workflow_resume_status") == "resumed":
            return JSONResponse(status_code=200, content={"status": "OK", "already_resumed": True, "workflow_resume_status": "resumed", "workflow": rec})

        last_dec = decisions[-1]
        action = str(last_dec.get("action") or "approve")
        lg_decision = str(last_dec.get("decision") or "APPROVED")
        approved_ids = list(last_dec.get("approved_emergency_ids") or [])
        wf_id = rec["workflow_id"]
        wf_status = {
            "approve": "approved_for_manual_dispatch",
            "reject": "rejected_by_human_reviewer",
            "escalate": "escalated_external",
        }.get(action, "approved_for_manual_dispatch")

        from mediflow_orchestrator.state import HumanApprovalDecision, HumanApprovalDecisionType

        resume_env = _adapter.resume_orchestrated_workflow(
            WorkflowResumeApprovalRequest(
                workflow_id=wf_id,
                decision=HumanApprovalDecision(
                    reviewer_id=str(last_dec["reviewer_id"]),
                    decision=HumanApprovalDecisionType(lg_decision),
                    approved_emergency_ids=approved_ids,
                    reviewer_note=str(last_dec.get("reason") or "Resumed saved decision"),
                    decided_at_utc=datetime.now(timezone.utc),
                ),
            )
        )
        if resume_env.status == "ERROR" or resume_env.status == "INTERRUPTED":
            err_txt = (
                resume_env.error.message
                if resume_env.error
                else "Workflow remained paused after retry attempt."
            )
            _execution_store.update_resume_status(
                execution_id,
                workflow_status=f"{rec.get('approval_status')}_resume_failed",
                workflow_resume_status="resume_failed",
                workflow_resume_error=sanitize_public_text(err_txt),
            )
            return JSONResponse(
                status_code=502,
                content={
                    "status": "ERROR",
                    "approval_saved": True,
                    "workflow_resume_status": "resume_failed",
                    "message": sanitize_public_text(err_txt),
                },
            )
        lg_status_out = resume_env.data.pipeline_status if resume_env.data else wf_status
        updated = _execution_store.update_resume_status(
            execution_id,
            workflow_status=wf_status,
            workflow_resume_status="resumed",
            workflow_resume_error=None,
            langgraph_status=lg_status_out,
        )
        _execution_store.set_agent_record(
            execution_id,
            "multi_agent_orchestrator",
            status="completed" if action == "approve" else wf_status,
            processing_details={
                "workflow_id": wf_id,
                "langgraph_status": lg_status_out,
                "workflow_resume_status": "resumed",
                "resumed_via_retry": True,
            },
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        _sync_execution_to_pg(execution_id)
        return JSONResponse(
            status_code=200,
            content={
                "status": "OK",
                "approval_saved": True,
                "workflow_resume_status": "resumed",
                "workflow": updated,
            },
        )
    finally:
        lock.release()


@app.post("/api/v1/ai/approvals/{execution_id}/approve")
def approve_execution(
    execution_id: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    return _apply_approval_decision(execution_id, "approve", body, current_user)


@app.post("/api/v1/ai/approvals/{execution_id}/reject")
def reject_execution(
    execution_id: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    return _apply_approval_decision(execution_id, "reject", body, current_user)


@app.post("/api/v1/ai/approvals/{execution_id}/escalate")
def escalate_execution(
    execution_id: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    return _apply_approval_decision(execution_id, "escalate", body, current_user)


@app.post("/api/v1/ai/workflows/{execution_id}/resume")
def resume_execution_endpoint(
    execution_id: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    return _apply_approval_decision(execution_id, "approve", body, current_user)


@app.post("/api/v1/ai/workflows/{execution_id}/cancel")
def cancel_execution_endpoint(
    execution_id: str,
    body: ApprovalActionBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Execution record not found."})
    if rec.get("approval_status") != "pending":
        return JSONResponse(
            status_code=409,
            content={"status": "ERROR", "message": f"Workflow already finalized ({rec.get('approval_status')})."},
        )
    try:
        clean_reviewer = _authoritative_reviewer_id(body.reviewer_id, current_user)
    except Exception as exc:
        return JSONResponse(status_code=403, content={"status": "ERROR", "message": str(exc)})
    entry = {
        "action": "cancel",
        "decision": "CANCELLED",
        "reviewer_id": clean_reviewer,
        "reason": body.reason.strip() or "Cancelled by human reviewer.",
        "decided_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    updated = _execution_store.record_decision(execution_id, "cancelled", entry, "cancelled")
    _execution_store.update_emergency(rec["emergency_id"], status="cancelled")
    _sync_execution_to_pg(execution_id)
    _emit(execution_id, "workflow_cancelled", f"Workflow cancelled by {clean_reviewer}.")
    return JSONResponse(status_code=200, content={"status": "OK", "decision": entry, "workflow": updated})


# ---------------------------------------------------------------------------
# Emergency Registration REST API (SQLite-backed, mirrors backend/ contract)
# ---------------------------------------------------------------------------

_VALID_BLOOD_GROUPS = frozenset({"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown"})
_ALLOWED_EMERGENCY_STATUSES = frozenset({
    "registered",
    "reported",
    "triaged",
    "coordinating",
    "awaiting_human_approval",
    "approved",
    "rejected",
    "escalated_external",
    "cancelled",
    "failed",
    "resolved",
})


class EmergencyRegistrationRequest(BaseModel):
    emergency_id: str = Field(min_length=1, max_length=128)
    patient_id: str = Field(min_length=1, max_length=128)
    clinician_id: str = Field(min_length=1, max_length=128)
    severity: str = Field(min_length=1, max_length=32)
    required_specialty: str = Field(min_length=1, max_length=64)
    required_bed_type: str = Field(default="icu", min_length=1, max_length=32)
    emergency_category: Optional[str] = Field(default=None, max_length=64)
    blood_group: Optional[str] = Field(default=None, max_length=16)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    requires_icu: Optional[bool] = None
    requires_ventilator: bool = False
    requires_oxygen: bool = False
    required_resources: Dict[str, Any] = Field(default_factory=dict)
    patient_condition: Optional[str] = Field(default=None, max_length=500)
    operational_notes: Optional[str] = Field(default=None, max_length=1000)
    request_timestamp_utc: Optional[str] = None


class EmergencyStatusUpdateBody(BaseModel):
    status: str = Field(min_length=1, max_length=64)
    note: Optional[str] = Field(default=None, max_length=1000)


def _derive_emergency_category(specialty: str) -> str:
    return {
        "cardiology": "cardiac",
        "trauma_care": "trauma",
        "neurology": "neurological",
        "orthopaedics": "orthopaedic",
        "emergency_care": "general_emergency",
        "critical_care": "general_emergency",
    }.get(specialty, "general_emergency")


def _normalize_blood_group(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    val = raw.strip()
    if not val:
        return None
    if val.lower() == "unknown":
        return "unknown"
    upper = val.upper()
    if upper not in _VALID_BLOOD_GROUPS:
        raise ValueError(
            f"Invalid blood_group '{raw}'. Allowed values: A+, A-, B+, B-, AB+, AB-, O+, O-, unknown."
        )
    return upper


def _build_validated_patient_request(body: EmergencyRegistrationRequest) -> tuple[PatientDispatchRequest, Optional[str], Dict[str, Any]]:
    severity_norm = body.severity.strip().lower()
    if severity_norm == "medium":
        severity_norm = "moderate"
    specialty_norm = body.required_specialty.strip().lower()
    bed_norm = body.required_bed_type.strip().lower()
    req_icu = True if bed_norm == "icu" else bool(body.requires_icu)
    blood_group = _normalize_blood_group(body.blood_group)

    ts_raw = (body.request_timestamp_utc or "").strip() or "2025-06-29T20:00:00Z"
    category = (body.emergency_category or "").strip().lower() or _derive_emergency_category(specialty_norm)

    extra_req = dict(body.required_resources or {})
    if body.requires_oxygen:
        extra_req["requires_oxygen"] = True
    if blood_group:
        extra_req["blood_group"] = blood_group

    custom_meta: Dict[str, Any] = {
        "requires_oxygen": bool(body.requires_oxygen),
        "required_resources": extra_req,
    }
    if blood_group:
        custom_meta["blood_group"] = blood_group
    if body.patient_condition and body.patient_condition.strip():
        custom_meta["patient_condition"] = body.patient_condition.strip()

    # Pass only supported AdditionalResourceRequirements fields; stash custom items safely.
    add_req: Dict[str, Any] = {
        "operational_notes": body.operational_notes.strip() if body.operational_notes else None,
        "custom_requirements": extra_req,
    }
    for int_key in (
        "min_available_general_beds",
        "min_available_icu_beds",
        "min_available_emergency_beds",
        "min_available_ventilators",
        "min_emergency_doctors",
        "min_nurses",
        "min_emergency_teams",
    ):
        if int_key in extra_req and extra_req[int_key] is not None:
            add_req[int_key] = extra_req[int_key]
    if "requires_emergency_team" in extra_req:
        add_req["requires_emergency_team"] = bool(extra_req["requires_emergency_team"])

    validated = PatientDispatchRequest.model_validate(
        {
            "patient_id": body.patient_id.strip(),
            "emergency_id": body.emergency_id.strip(),
            "latitude": body.latitude,
            "longitude": body.longitude,
            "emergency_category": category,
            "clinician_confirmed_severity": severity_norm,
            "severity_source": "clinician_confirmed",
            "confirmed_by_clinician_id": body.clinician_id.strip(),
            "required_specialty": specialty_norm,
            "requires_icu": req_icu,
            "requires_ventilator": bool(body.requires_ventilator),
            "required_bed_type": bed_norm,
            "additional_resource_requirements": add_req,
            "request_timestamp_utc": ts_raw,
            "metadata": custom_meta,
        }
    )
    return validated, blood_group, extra_req


@app.post("/api/v1/emergencies", status_code=201)
def register_emergency(
    req: EmergencyRegistrationRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    try:
        validated, blood_group, extra_req = _build_validated_patient_request(req)
    except Exception as exc:
        return JSONResponse(
            status_code=422,
            content={
                "status": "ERROR",
                "code": "VALIDATION_ERROR",
                "message": sanitize_public_text(str(exc)),
            },
        )

    record = {
        "emergency_id": validated.emergency_id,
        "patient_id": validated.patient_id,
        "clinician_id": validated.confirmed_by_clinician_id,
        "emergency_category": validated.emergency_category.value,
        "severity": validated.clinician_confirmed_severity.value,
        "required_specialty": validated.required_specialty.value,
        "required_bed_type": validated.required_bed_type.value,
        "requires_icu": validated.requires_icu,
        "requires_ventilator": validated.requires_ventilator,
        "requires_oxygen": bool(req.requires_oxygen),
        "blood_group": blood_group,
        "latitude": validated.latitude,
        "longitude": validated.longitude,
        "required_resources": extra_req,
        "patient_condition": req.patient_condition.strip() if req.patient_condition else None,
        "operational_notes": req.operational_notes.strip() if req.operational_notes else None,
        "request_timestamp_utc": validated.request_timestamp_utc.isoformat(),
        "status": "registered",
        "validation_status": "VALID",
        "patient_request": validated.model_dump(mode="json"),
    }
    try:
        saved = _execution_store.register_emergency(record)
    except ValueError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "status": "ERROR",
                "code": "DUPLICATE_EMERGENCY_ID",
                "message": str(exc),
            },
        )

    _ws_manager.broadcast_threadsafe(
        {
            "event_type": "emergency_registered",
            "emergency_id": saved["emergency_id"],
            "agent": "emergency_intelligence",
            "status": "registered",
            "message": (
                f"Emergency {saved['emergency_id']} registered "
                f"(patient={saved['patient_id']}, severity={saved['severity']}, "
                f"specialty={saved['required_specialty']}"
                + (f", blood_group={saved['blood_group']}" if saved.get("blood_group") else "")
                + ")."
            ),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "details": {"status": "registered", "validation_status": "VALID"},
        }
    )
    return JSONResponse(status_code=201, content=saved)


def _build_live_hospital_map() -> Dict[str, Dict[str, Any]]:
    try:
        report_dict = _get_current_report_with_overrides()
        return {
            str((h.get("profile") or {}).get("hospital_id") or "").upper(): h
            for h in (report_dict.get("hospitals") or [])
        }
    except Exception:
        return {}


def _enrich_emergency_record(rec: Dict[str, Any], hospital_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Attach latest real execution recommendation and LIVE hospital capacity for Home Desk."""
    eid = str(rec.get("emergency_id") or "")
    exec_rec = (
        _execution_store.get(rec["latest_execution_id"])
        if rec.get("latest_execution_id")
        else None
    ) or _execution_store.get_latest_execution_for_emergency(eid)

    if exec_rec is None:
        raw_st = str(rec.get("status") or "registered").lower()
        return {
            **rec,
            "has_assessment": False,
            "assessment_status": "coordinating" if raw_st == "coordinating" else "pending",
            "recommended_hospital_id": None,
            "recommended_hospital_name": None,
            "distance_km": None,
            "compatible_count": 0,
            "confirmed_available_general_beds": None,
            "confirmed_available_icu_beds": None,
            "confirmed_available_ventilators": None,
            "recommended_hospital_status": None,
            "approval_status": "pending",
            "bed_reserved": bool(rec.get("bed_reserved", False)),
            "allocation_id": rec.get("allocation_id"),
            "needs_reassessment": False,
            "recommendation_explanation": None,
        }

    res = exec_rec.get("result") or {}
    disp = res.get("dispatch_recommendation") or {}
    top = disp.get("recommended_hospital") if isinstance(disp.get("recommended_hospital"), dict) else None
    alts = disp.get("alternative_hospitals") if isinstance(disp.get("alternative_hospitals"), list) else []
    opt_assigns = (
        ((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or []
    )
    matched_assign = next(
        (a for a in opt_assigns if isinstance(a, dict) and str(a.get("emergency_id") or "") == eid),
        None,
    )

    rec_hid = (
        str(matched_assign.get("assigned_hospital_id")).upper()
        if matched_assign and matched_assign.get("assigned_hospital_id")
        else (str(top.get("hospital_id")).upper() if top and top.get("hospital_id") else None)
    )
    live_h = hospital_map.get(rec_hid) if rec_hid else None
    live_prof = (live_h or {}).get("profile") or {}
    live_obs = (live_h or {}).get("observed_dispatchable_resources") or {}
    live_da = (live_h or {}).get("dispatch_assessment") or {}

    dist_val = (
        matched_assign.get("distance_km")
        if matched_assign and matched_assign.get("distance_km") is not None
        else (top.get("distance_km") if top else None)
    )
    exec_status_lower = str(exec_rec.get("status") or "").lower()
    if exec_status_lower == "running":
        assess_status = "coordinating"
    elif exec_status_lower == "failed":
        assess_status = "failed"
    elif rec_hid:
        assess_status = "assessed"
    else:
        assess_status = "no_suitable_hospital"

    decisions = exec_rec.get("decision_history") or []
    latest_dec = decisions[-1] if decisions else {}
    bed_reserved = bool(rec.get("bed_reserved") or latest_dec.get("bed_reserved"))
    alloc_id = rec.get("allocation_id") or latest_dec.get("allocation_id")

    return {
        **rec,
        "latest_execution_id": exec_rec.get("execution_id"),
        "latest_workflow_id": exec_rec.get("workflow_id"),
        "has_assessment": True,
        "assessment_status": assess_status,
        "recommended_hospital_id": rec_hid,
        "recommended_hospital_name": live_prof.get("hospital_name") or (top.get("hospital_name") if top else None),
        "distance_km": dist_val,
        "compatible_count": (1 if top else 0) + len(alts),
        "confirmed_available_general_beds": live_obs.get("available_general_beds") if live_h else None,
        "confirmed_available_icu_beds": live_obs.get("available_icu_beds") if live_h else None,
        "confirmed_available_ventilators": live_obs.get("available_ventilators") if live_h else None,
        "recommended_hospital_status": live_da.get("operating_status") if live_h else None,
        "approval_status": exec_rec.get("approval_status", "pending"),
        "bed_reserved": bed_reserved,
        "allocation_id": alloc_id,
        "needs_reassessment": bool(exec_rec.get("needs_reassessment", False)),
        "recommendation_explanation": disp.get("recommendation_explanation"),
    }


@app.get("/api/v1/emergencies")
def list_registered_emergencies(
    emergency_status: Optional[str] = Query(default=None, alias="status"),
    severity: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    include_raw: bool = Query(default=False, description="Include bulky nested patient_request payload when true."),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items, total = _execution_store.list_emergencies(
        status=emergency_status,
        severity=severity,
        limit=limit,
    )
    hospital_map = _build_live_hospital_map()
    enriched = []
    for it in items:
        row = _enrich_emergency_record(it, hospital_map)
        if not include_raw:
            row = {k: v for k, v in row.items() if k != "patient_request"}
        enriched.append(row)
    return JSONResponse(status_code=200, content={"items": enriched, "total": total, "limit": limit})


@app.get("/api/v1/emergencies/{emergency_id}")
def get_registered_emergency(
    emergency_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    rec = _execution_store.get_emergency(emergency_id)
    if rec is None:
        return JSONResponse(
            status_code=404,
            content={
                "status": "ERROR",
                "code": "EMERGENCY_NOT_FOUND",
                "message": "Emergency record not found.",
            },
        )
    return JSONResponse(status_code=200, content=_enrich_emergency_record(rec, _build_live_hospital_map()))


@app.get("/api/v1/ai/allocations")
def list_allocations_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _execution_store.list_allocation_history(limit=limit)
    return JSONResponse(status_code=200, content={"items": items, "total": len(items)})


@app.patch("/api/v1/emergencies/{emergency_id}/status")
def update_registered_emergency_status(
    emergency_id: str,
    body: EmergencyStatusUpdateBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN, Role.DISPATCH_OPERATOR)),
) -> JSONResponse:
    new_status = body.status.strip().lower()
    if new_status not in _ALLOWED_EMERGENCY_STATUSES:
        return JSONResponse(
            status_code=422,
            content={
                "status": "ERROR",
                "code": "INVALID_STATUS",
                "message": f"Invalid status '{body.status}'. Allowed: {sorted(_ALLOWED_EMERGENCY_STATUSES)}",
            },
        )
    updated = _execution_store.update_emergency(
        emergency_id,
        status=new_status,
        status_note=body.note.strip() if body.note else None,
    )
    if updated is None:
        return JSONResponse(
            status_code=404,
            content={
                "status": "ERROR",
                "code": "EMERGENCY_NOT_FOUND",
                "message": f"Emergency '{emergency_id}' not found.",
            },
        )
    return JSONResponse(status_code=200, content=updated)


class TargetPredictionRequest(BaseModel):
    as_of_timestamp_utc: Optional[str] = None
    hospital_id: Optional[str] = None
    model_version: Optional[str] = Field(default="v1", max_length=64)


@app.post("/api/v1/ai/predictions/general-beds")
def predict_general_beds(
    req: TargetPredictionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    try:
        overrides = _execution_store.get_hospital_overrides()
        return JSONResponse(
            status_code=200,
            content=_model_service.predict_general_beds(
                req.as_of_timestamp_utc, req.hospital_id, hospital_overrides=overrides
            ),
        )
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": f"{type(exc).__name__}: {exc}"})


@app.post("/api/v1/ai/predictions/icu-beds")
def predict_icu_beds(
    req: TargetPredictionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    try:
        overrides = _execution_store.get_hospital_overrides()
        return JSONResponse(
            status_code=200,
            content=_model_service.predict_icu_beds(
                req.as_of_timestamp_utc, req.hospital_id, hospital_overrides=overrides
            ),
        )
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": f"{type(exc).__name__}: {exc}"})


@app.post("/api/v1/ai/predictions/emergency-demand")
def predict_emergency_demand(
    req: TargetPredictionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    try:
        overrides = _execution_store.get_hospital_overrides()
        return JSONResponse(
            status_code=200,
            content=_model_service.predict_emergency_demand(
                req.as_of_timestamp_utc,
                req.hospital_id,
                model_version=req.model_version or "v1",
                hospital_overrides=overrides,
            ),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "ERROR", "message": str(exc)})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(f"{type(exc).__name__}: {exc}")})


@app.get("/api/v1/ai/predictions/history")
def get_prediction_history_endpoint(
    hospital_id: Optional[str] = Query(default=None, max_length=32),
    model_name: Optional[str] = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _model_service.get_prediction_history(
        hospital_id=hospital_id,
        model_name=model_name,
        limit=limit,
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "total": len(items),
            "is_synthetic_data": True,
            "items": items,
        },
    )


@app.post("/api/v1/ai/predictions/emergency-demand/compare")
def compare_emergency_demand(
    req: TargetPredictionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    try:
        return JSONResponse(
            status_code=200,
            content=_model_service.compare_emergency_demand_versions(
                req.as_of_timestamp_utc,
                req.hospital_id,
            ),
        )
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(f"{type(exc).__name__}: {exc}")})


def _apply_hospital_overrides(report_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Apply persisted SQLite hospital status/capacity overrides non-destructively."""
    overrides = _execution_store.get_hospital_overrides()
    if not overrides or not isinstance(report_dict.get("hospitals"), list):
        return report_dict

    hospitals = report_dict["hospitals"]
    op_count = 0
    lim_count = 0
    unavail_count = 0
    elig_ids: List[str] = []
    restr_ids: List[str] = []
    excl_ids: List[str] = []
    unavail_ids: List[str] = []

    for h in hospitals:
        hid = str((h.get("profile") or {}).get("hospital_id") or "")
        ov = overrides.get(hid)
        da = h.setdefault("dispatch_assessment", {})
        obs = h.setdefault("observed_dispatchable_resources", {})
        if ov:
            if "operating_status" in ov and ov["operating_status"]:
                st = str(ov["operating_status"])
                da["operating_status"] = st
                if st == "Completely Unavailable":
                    da["dispatch_eligible"] = False
                    da["dispatch_status"] = "EXCLUDED_UNAVAILABLE"
                    da["dispatch_capacity_factor"] = 0.0
                    da["exclusion_reasons"] = list(da.get("exclusion_reasons") or []) or ["MANUAL_OPERATIONAL_CLOSURE"]
                    obs["available_general_beds"] = 0
                    obs["available_icu_beds"] = 0
                    obs["available_emergency_beds"] = 0
                    obs["available_ventilators"] = 0
                elif st == "Temporarily Limited":
                    da["dispatch_eligible"] = True
                    da["dispatch_status"] = "ELIGIBLE_RESTRICTED"
                    da["dispatch_capacity_factor"] = 0.5
                    da["exclusion_reasons"] = []
                else:
                    da["dispatch_eligible"] = True
                    da["dispatch_status"] = "ELIGIBLE"
                    da["dispatch_capacity_factor"] = 1.0
                    da["exclusion_reasons"] = []
            for field in (
                "available_general_beds",
                "available_icu_beds",
                "available_emergency_beds",
                "available_ventilators",
            ):
                if field in ov and ov[field] is not None and da.get("operating_status") != "Completely Unavailable":
                    obs[field] = int(ov[field])

        cur_st = str(da.get("operating_status") or "Operational")
        if cur_st == "Operational":
            op_count += 1
        elif cur_st == "Temporarily Limited":
            lim_count += 1
        else:
            unavail_count += 1
            unavail_ids.append(hid)

        if da.get("dispatch_eligible"):
            elig_ids.append(hid)
            if float(da.get("dispatch_capacity_factor", 1.0)) < 1.0:
                restr_ids.append(hid)
        else:
            excl_ids.append(hid)

    report_dict["summary"] = {
        **(report_dict.get("summary") or {}),
        "total_hospitals": len(hospitals),
        "operational_count": op_count,
        "temporarily_limited_count": lim_count,
        "completely_unavailable_count": unavail_count,
        "eligible_count": len(elig_ids),
        "eligible_restricted_count": len(restr_ids),
        "excluded_count": len(excl_ids),
        "eligible_hospital_ids": elig_ids,
        "restricted_eligible_hospital_ids": restr_ids,
        "excluded_hospital_ids": excl_ids,
        "unavailable_hospital_ids": unavail_ids,
    }
    return report_dict


_base_report_cache_lock = threading.Lock()
_base_report_cache: Dict[str, Any] = {"key": None, "data": None}


def _get_current_report_with_overrides(as_of_timestamp_utc: Optional[datetime] = None) -> Dict[str, Any]:
    import copy

    report_path = _resolve_report_path(None, as_of_timestamp_utc, force_live=False)
    if report_path:
        p = Path(report_path)
        try:
            cache_key = (str(p.resolve()), p.stat().st_mtime_ns, str(as_of_timestamp_utc or ""))
            with _base_report_cache_lock:
                if _base_report_cache["key"] == cache_key and _base_report_cache["data"] is not None:
                    base_dict = copy.deepcopy(_base_report_cache["data"])
                    return _apply_hospital_overrides(base_dict)
        except OSError:
            cache_key = None
    else:
        cache_key = None

    env = _adapter.get_hospital_intelligence(
        req=HospitalIntelligenceQueryRequest(as_of_timestamp_utc=as_of_timestamp_utc, max_resource_staleness_minutes=0),
        report_source_path=Path(report_path) if report_path else None,
    )
    if env.status == "ERROR" or not env.data:
        raise RuntimeError(env.error.message if env.error else "Hospital report unavailable.")
    base_dict = env.data.report.model_dump(mode="json")
    if cache_key is not None:
        with _base_report_cache_lock:
            _base_report_cache["key"] = cache_key
            _base_report_cache["data"] = base_dict
        return _apply_hospital_overrides(copy.deepcopy(base_dict))
    return _apply_hospital_overrides(base_dict)


class HospitalStatusUpdateBody(BaseModel):
    operating_status: str = Field(min_length=1, max_length=64)


class HospitalResourcesUpdateBody(BaseModel):
    available_general_beds: Optional[int] = Field(default=None, ge=0)
    available_icu_beds: Optional[int] = Field(default=None, ge=0)
    available_emergency_beds: Optional[int] = Field(default=None, ge=0)
    available_ventilators: Optional[int] = Field(default=None, ge=0)


_ALLOWED_OPERATING_STATUSES = frozenset({
    "Operational",
    "Temporarily Limited",
    "Completely Unavailable",
})


@app.get("/api/v1/hospitals")
def list_hospitals_endpoint(
    city: Optional[str] = Query(default=None),
    operating_status: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    try:
        report_dict = _get_current_report_with_overrides()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(str(exc))})
    items = report_dict.get("hospitals") or []
    if city:
        c = city.strip().lower()
        items = [h for h in items if str((h.get("profile") or {}).get("city") or "").lower() == c]
    if operating_status:
        st = operating_status.strip().lower()
        items = [h for h in items if str((h.get("dispatch_assessment") or {}).get("operating_status") or "").lower() == st]
    return JSONResponse(
        status_code=200,
        content={"items": items[:limit], "total": len(items), "summary": report_dict.get("summary")},
    )


@app.get("/api/v1/hospitals/{hospital_id}")
def get_hospital_endpoint(
    hospital_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    hid = hospital_id.strip().upper()
    try:
        report_dict = _get_current_report_with_overrides()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(str(exc))})
    for h in report_dict.get("hospitals") or []:
        if str((h.get("profile") or {}).get("hospital_id") or "").upper() == hid:
            return JSONResponse(status_code=200, content=h)
    return JSONResponse(status_code=404, content={"status": "ERROR", "message": f"Hospital '{hid}' not found."})


@app.patch("/api/v1/hospitals/{hospital_id}/status")
def update_hospital_status_endpoint(
    hospital_id: str,
    body: HospitalStatusUpdateBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN, Role.HOSPITAL_ADMIN)),
) -> JSONResponse:
    hid = hospital_id.strip().upper()
    require_hospital_scope(hid, current_user)
    new_status = body.operating_status.strip()
    if new_status not in _ALLOWED_OPERATING_STATUSES:
        return JSONResponse(
            status_code=422,
            content={"status": "ERROR", "message": f"Invalid operating_status '{new_status}'. Allowed: {sorted(_ALLOWED_OPERATING_STATUSES)}"},
        )
    try:
        report_dict = _get_current_report_with_overrides()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(str(exc))})
    target = next((h for h in report_dict.get("hospitals") or [] if str((h.get("profile") or {}).get("hospital_id") or "").upper() == hid), None)
    if target is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": f"Hospital '{hid}' not found."})

    saved = _execution_store.upsert_hospital_override(hid, {"operating_status": new_status})
    _model_service.invalidate_cache()
    updated_report = _apply_hospital_overrides(report_dict)
    updated_h = next((h for h in updated_report["hospitals"] if h["profile"]["hospital_id"].upper() == hid), target)
    refreshed_forecasts = _refresh_single_hospital_forecasts(hid)
    affected = _execution_store.find_pending_executions_for_hospital(hid)
    for aff in affected:
        _execution_store.mark_execution_needs_reassessment(
            aff["execution_id"],
            f"Hospital {hid} status changed to {new_status}.",
            hid,
        )
        _emit(
            aff["execution_id"],
            "capacity_change_affects_execution",
            f"Hospital {hid} status changed to {new_status}. Reassessment or Dynamic Replanning recommended before approval.",
            "dynamic_replanning",
        )
    _ws_manager.broadcast_threadsafe(
        {
            "event_type": "hospital_updated",
            "agent": "hospital_intelligence",
            "status": "completed",
            "message": f"Hospital {hid} status updated to {new_status} and forecasts refreshed.",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "details": {
                "hospital_id": hid,
                "operating_status": new_status,
                "forecast_refreshed": refreshed_forecasts is not None,
                "affected_execution_ids": [a["execution_id"] for a in affected],
            },
        }
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "override": saved,
            "hospital": updated_h,
            "summary": updated_report["summary"],
            "refreshed_forecasts": refreshed_forecasts,
            "affected_executions": affected,
        },
    )


@app.put("/api/v1/hospitals/{hospital_id}/resources")
def update_hospital_resources_endpoint(
    hospital_id: str,
    body: HospitalResourcesUpdateBody,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN, Role.HOSPITAL_ADMIN)),
) -> JSONResponse:
    hid = hospital_id.strip().upper()
    require_hospital_scope(hid, current_user)
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    if not changes:
        return JSONResponse(status_code=422, content={"status": "ERROR", "message": "Provide at least one resource field to update."})
    try:
        report_dict = _get_current_report_with_overrides()
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(str(exc))})
    target = next((h for h in report_dict.get("hospitals") or [] if str((h.get("profile") or {}).get("hospital_id") or "").upper() == hid), None)
    if target is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": f"Hospital '{hid}' not found."})

    prof = target.get("profile") or {}
    cap_map = {
        "available_general_beds": int(prof.get("general_bed_capacity") or 9999),
        "available_icu_beds": int(prof.get("icu_bed_capacity") or 9999),
        "available_emergency_beds": int(prof.get("emergency_bed_capacity") or 9999),
        "available_ventilators": int(prof.get("ventilator_capacity") or 9999),
    }
    for field, val in changes.items():
        if val > cap_map[field]:
            return JSONResponse(
                status_code=422,
                content={"status": "ERROR", "message": f"{field} ({val}) exceeds physical capacity ({cap_map[field]}) for {hid}."},
            )

    saved = _execution_store.upsert_hospital_override(hid, changes)
    _model_service.invalidate_cache()
    updated_report = _apply_hospital_overrides(report_dict)
    updated_h = next((h for h in updated_report["hospitals"] if h["profile"]["hospital_id"].upper() == hid), target)
    refreshed_forecasts = _refresh_single_hospital_forecasts(hid)
    affected = _execution_store.find_pending_executions_for_hospital(hid)
    for aff in affected:
        _execution_store.mark_execution_needs_reassessment(
            aff["execution_id"],
            f"Hospital {hid} available capacity updated: {changes}.",
            hid,
        )
        _emit(
            aff["execution_id"],
            "capacity_change_affects_execution",
            f"Hospital {hid} capacity updated. Reassessment recommended before final approval.",
            "dynamic_replanning",
        )
    _ws_manager.broadcast_threadsafe(
        {
            "event_type": "hospital_updated",
            "agent": "hospital_intelligence",
            "status": "completed",
            "message": f"Hospital {hid} available capacity updated and forecasts refreshed.",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "details": {
                "hospital_id": hid,
                "changes": changes,
                "forecast_refreshed": refreshed_forecasts is not None,
                "affected_execution_ids": [a["execution_id"] for a in affected],
            },
        }
    )
    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "override": saved,
            "hospital": updated_h,
            "summary": updated_report["summary"],
            "refreshed_forecasts": refreshed_forecasts,
            "affected_executions": affected,
        },
    )


def _refresh_single_hospital_forecasts(
    hospital_id: str,
    as_of_timestamp_utc: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Rebuild fresh features (with live bed overrides) and run all 3 v1 models + demand v2 for one hospital."""
    try:
        overrides = _execution_store.get_hospital_overrides()
        gen = _model_service.predict_general_beds(as_of_timestamp_utc, hospital_id, hospital_overrides=overrides)
        icu = _model_service.predict_icu_beds(as_of_timestamp_utc, hospital_id, hospital_overrides=overrides)
        dem_v1 = _model_service.predict_emergency_demand(
            as_of_timestamp_utc, hospital_id, model_version="v1", hospital_overrides=overrides
        )
        dem_v2 = _model_service.predict_emergency_demand(
            as_of_timestamp_utc, hospital_id, model_version="v2", hospital_overrides=overrides
        )
        return {
            "hospital_id": hospital_id,
            "as_of_timestamp_utc": gen["as_of_timestamp_utc"],
            "forecast_refreshed_at_utc": datetime.now(timezone.utc).isoformat(),
            "is_stale": False,
            "override_applied": bool(gen["predictions"][0].get("override_applied")),
            "general_beds": gen["predictions"][0],
            "icu_beds": icu["predictions"][0],
            "emergency_demand_v1": dem_v1["predictions"][0],
            "emergency_demand_v2": dem_v2["predictions"][0],
        }
    except Exception:
        return None


@app.post("/api/v1/ai/predictions/refresh")
def refresh_all_predictions(
    req: TargetPredictionRequest,
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    """Force fresh feature rebuild and live inference across all 3 v1 models + Demand V2."""
    _model_service.invalidate_cache()
    try:
        if req.hospital_id:
            hid = req.hospital_id.strip().upper()
            refreshed = _refresh_single_hospital_forecasts(hid, req.as_of_timestamp_utc)
            if refreshed is None:
                return JSONResponse(status_code=404, content={"status": "ERROR", "message": f"Hospital '{hid}' not found or forecast unavailable."})
            return JSONResponse(status_code=200, content={"status": "OK", "scope": "single_hospital", **refreshed})

        overrides = _execution_store.get_hospital_overrides()
        gen = _model_service.predict_general_beds(req.as_of_timestamp_utc, hospital_overrides=overrides)
        icu = _model_service.predict_icu_beds(req.as_of_timestamp_utc, hospital_overrides=overrides)
        dem_v1 = _model_service.predict_emergency_demand(req.as_of_timestamp_utc, model_version="v1", hospital_overrides=overrides)
        dem_v2 = _model_service.predict_emergency_demand(req.as_of_timestamp_utc, model_version="v2", hospital_overrides=overrides)
        persisted_rows = (
            _persist_prediction_rows_to_pg(gen)
            + _persist_prediction_rows_to_pg(icu)
            + _persist_prediction_rows_to_pg(dem_v1)
            + _persist_prediction_rows_to_pg(dem_v2)
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "OK",
                "scope": "all_hospitals",
                "as_of_timestamp_utc": gen["as_of_timestamp_utc"],
                "forecast_refreshed_at_utc": datetime.now(timezone.utc).isoformat(),
                "is_stale": False,
                "hospital_count": gen["hospital_count"],
                "persisted_forecast_rows": persisted_rows,
                "models": {
                    "general_beds": {"model_version": gen["model_version"], "duration_ms": gen["inference_duration_ms"], "out_of_range_count": gen["out_of_range_count"]},
                    "icu_beds": {"model_version": icu["model_version"], "duration_ms": icu["inference_duration_ms"], "out_of_range_count": icu["out_of_range_count"]},
                    "emergency_demand_v1": {"model_version": dem_v1["model_version"], "duration_ms": dem_v1["inference_duration_ms"], "out_of_range_count": dem_v1["out_of_range_count"]},
                    "emergency_demand_v2": {"model_version": dem_v2["model_version"], "duration_ms": dem_v2["inference_duration_ms"], "out_of_range_count": dem_v2["out_of_range_count"]},
                },
            },
        )
    except Exception as exc:
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(f"{type(exc).__name__}: {exc}")})


@app.get("/api/v1/dashboard/summary")
def dashboard_summary_endpoint(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    """Aggregate real persisted counts across emergencies, workflows, and hospitals."""
    emgs, total_emgs = _execution_store.list_emergencies(limit=200)
    by_status: Dict[str, int] = {}
    by_severity: Dict[str, int] = {}
    for e in emgs:
        st = str(e.get("status") or "registered")
        sev = str(e.get("severity") or "low")
        by_status[st] = by_status.get(st, 0) + 1
        by_severity[sev] = by_severity.get(sev, 0) + 1

    pending_approvals = len(_execution_store.list_pending_approvals())
    recent_execs = _execution_store.list_recent(limit=200)

    hospital_totals = {
        "total_hospitals": 0,
        "operational": 0,
        "limited": 0,
        "unavailable": 0,
        "available_general_beds": 0,
        "available_icu_beds": 0,
        "available_ventilators": 0,
        "expected_emergency_demand_3h": 0.0,
    }
    try:
        report_dict = _get_current_report_with_overrides()
        s = report_dict.get("summary") or {}
        hospital_totals["total_hospitals"] = int(s.get("total_hospitals") or 0)
        hospital_totals["operational"] = int(s.get("operational_count") or 0)
        hospital_totals["limited"] = int(s.get("temporarily_limited_count") or 0)
        hospital_totals["unavailable"] = int(s.get("completely_unavailable_count") or 0)
        for h in report_dict.get("hospitals") or []:
            obs = h.get("observed_dispatchable_resources") or {}
            fc = h.get("forecast_t_plus_3h") or {}
            hospital_totals["available_general_beds"] += int(obs.get("available_general_beds") or 0)
            hospital_totals["available_icu_beds"] += int(obs.get("available_icu_beds") or 0)
            hospital_totals["available_ventilators"] += int(obs.get("available_ventilators") or 0)
            hospital_totals["expected_emergency_demand_3h"] += float(fc.get("predicted_emergency_arrivals_next_3h_raw") or 0.0)
        hospital_totals["expected_emergency_demand_3h"] = round(hospital_totals["expected_emergency_demand_3h"], 1)
    except Exception:
        pass

    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "hospitals": hospital_totals,
            "emergencies": {
                "total": total_emgs,
                "critical": by_severity.get("critical", 0),
                "by_status": by_status,
                "by_severity": by_severity,
                "pending_approvals": pending_approvals,
                "completed_allocations": by_status.get("approved", 0) + by_status.get("resolved", 0),
            },
            "executions": {
                "total": len(recent_execs),
            },
        },
    )


@app.post("/api/v1/ai/hospital-intelligence")
def hospital_intelligence(
    req: HospitalIntelligenceQueryRequest,
    live_inference: bool = Query(
        default=True,
        description="Runs live XGBoost inference across all 50 hospitals by default. Set false only for static snapshot comparison.",
    ),
    force_refresh: bool = Query(
        default=False,
        description="Bypass smart TTL cache and force immediate fresh inference.",
    ),
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    if live_inference:
        try:
            overrides = _execution_store.get_hospital_overrides()
            report, inf_meta = _model_service.generate_live_snapshot_with_meta(
                as_of_timestamp_utc=req.as_of_timestamp_utc,
                max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                hospital_overrides=overrides,
                force_refresh=force_refresh,
            )
            from integration_contract.schemas import APIResponseEnvelope, HospitalIntelligenceResponse

            env = APIResponseEnvelope(
                correlation_id=x_correlation_id,
                status="OK",
                data=HospitalIntelligenceResponse(report=report),
                warnings=list(report.safety_notices),
            )
            payload = env.model_dump(mode="json")
            payload["data"]["report"] = _apply_hospital_overrides(payload["data"]["report"])
            payload["data"]["inference_metadata"] = inf_meta
            return JSONResponse(status_code=200, content=payload)
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "ERROR",
                    "error": {
                        "code": "MODEL_INFERENCE_FAILED",
                        "message": sanitize_public_text(f"Live model inference failed: {type(exc).__name__}: {exc}"),
                        "http_status": 503,
                        "stage": "hospital_intelligence",
                        "retryable": True,
                    },
                    "data": None,
                },
            )

    report_path = _resolve_report_path(None, req.as_of_timestamp_utc, force_live=False)
    env = _adapter.get_hospital_intelligence(
        req=req,
        report_source_path=Path(report_path) if report_path else None,
        correlation_id=x_correlation_id,
    )
    if env.status == "ERROR" or not env.data:
        return _to_http_response(env)
    payload = env.model_dump(mode="json")
    payload["data"]["report"] = _apply_hospital_overrides(payload["data"]["report"])
    payload["data"]["inference_metadata"] = {
        "source": "SNAPSHOT_JSON",
        "as_of_timestamp_utc": payload["data"]["report"].get("as_of_timestamp_utc"),
        "predicted_at_utc": None,
        "inference_duration_ms": None,
        "is_synthetic_data": True,
        "is_confirmed_availability": False,
    }
    return JSONResponse(status_code=200, content=payload)


@app.post("/api/v1/ai/dispatch/recommend")
def recommend_dispatch(
    req: SingleDispatchRecommendationRequest,
    live_inference: bool = Query(default=True, description="Run live XGBoost inference by default."),
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    resolved = _resolve_report_path(
        req.report_source_path,
        req.patient_request.request_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.recommend_single_dispatch(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/optimization/batch")
def batch_optimization(
    req: BatchDispatchOptimizationRequest,
    live_inference: bool = Query(default=True, description="Run live XGBoost inference by default."),
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    resolved = _resolve_report_path(
        req.report_source_path,
        req.as_of_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.run_batch_optimization(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/workflows/start")
def workflow_start(
    req: WorkflowStartRequest,
    live_inference: bool = Query(default=True, description="Run live XGBoost inference by default."),
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    resolved = _resolve_report_path(
        req.report_source_path,
        req.as_of_timestamp_utc,
        force_live=live_inference,
    )
    effective_req = req.model_copy(update={"report_source_path": resolved})
    return _to_http_response(
        _adapter.start_orchestrated_workflow(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/workflows/{workflow_id}/approve")
def workflow_approve(
    workflow_id: str,
    req: WorkflowResumeApprovalRequest,
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(_require_approval_actor),
) -> JSONResponse:
    if not _universal_approval_enabled() and current_user.role == Role.HOSPITAL_ADMIN:
        matched = next((it for it in _execution_store.list_recent(limit=200) if it.get("workflow_id") == workflow_id), None)
        if not matched or not is_hospital_admin_for(current_user, _execution_hospital_codes(matched)):
            raise HTTPException(status_code=403, detail="You can only approve requests assigned to your hospital.")
    effective_decision = req.decision
    if current_user.auth_source != "local_dev_unauthenticated":
        effective_decision = req.decision.model_copy(update={"reviewer_id": current_user.reviewer_identity})
    effective_req = req.model_copy(update={"workflow_id": workflow_id, "decision": effective_decision})
    return _to_http_response(
        _adapter.resume_orchestrated_workflow(effective_req, correlation_id=x_correlation_id)
    )


@app.post("/api/v1/ai/replanning/evaluate")
def evaluate_replanning(
    req: DynamicReplanningRequest,
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    return _to_http_response(
        _adapter.evaluate_dynamic_replanning(req, correlation_id=x_correlation_id)
    )


class ExecutionReplanRequest(BaseModel):
    excluded_hospital_id: Optional[str] = Field(default=None, max_length=64)
    reason: str = Field(default="Staff requested an alternative hospital.", min_length=1, max_length=1000)
    trigger_type: str = Field(default="OPERATIONAL_STATUS_CHANGED", max_length=64)
    reviewer_id: Optional[str] = Field(default=None, max_length=128)
    persist_hospital_closure: bool = False


def _exclude_hospitals_in_report(report_dict: Dict[str, Any], excluded_ids: List[str], reason: str) -> Dict[str, Any]:
    """Return a deep-copied HospitalIntelligenceReport dict with specified hospitals excluded."""
    import copy

    excl_set = {x.strip().upper() for x in excluded_ids if x and x.strip()}
    upd = copy.deepcopy(report_dict)
    for h_rec in upd.get("hospitals") or []:
        hid = str((h_rec.get("profile") or {}).get("hospital_id") or "").upper()
        if hid in excl_set:
            h_rec["dispatch_assessment"]["operating_status"] = "Completely Unavailable"
            h_rec["dispatch_assessment"]["dispatch_eligible"] = False
            h_rec["dispatch_assessment"]["dispatch_status"] = "EXCLUDED_UNAVAILABLE"
            h_rec["dispatch_assessment"]["dispatch_capacity_factor"] = 0.0
            h_rec["dispatch_assessment"]["exclusion_reasons"] = [reason[:80] or "EXCLUDED_FOR_REPLANNING"]
            obs = h_rec.get("observed_dispatchable_resources") or {}
            for k in (
                "available_general_beds", "available_icu_beds", "available_emergency_beds",
                "available_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
                "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
                "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
            ):
                if k in obs:
                    obs[k] = 0
    op, lim, unavail, elig, restr, excl = [], [], [], [], [], []
    for h_rec in upd.get("hospitals") or []:
        hid = str((h_rec.get("profile") or {}).get("hospital_id") or "")
        st = h_rec["dispatch_assessment"]["operating_status"]
        if st == "Operational":
            op.append(hid)
        elif st == "Temporarily Limited":
            lim.append(hid)
        else:
            unavail.append(hid)
        if h_rec["dispatch_assessment"]["dispatch_eligible"]:
            elig.append(hid)
            if float(h_rec["dispatch_assessment"].get("dispatch_capacity_factor", 1.0)) < 1.0:
                restr.append(hid)
        else:
            excl.append(hid)
    upd["summary"] = {
        **(upd.get("summary") or {}),
        "total_hospitals": len(upd.get("hospitals") or []),
        "operational_count": len(op),
        "temporarily_limited_count": len(lim),
        "completely_unavailable_count": len(unavail),
        "eligible_count": len(elig),
        "eligible_restricted_count": len(restr),
        "excluded_count": len(excl),
        "eligible_hospital_ids": elig,
        "restricted_eligible_hospital_ids": restr,
        "excluded_hospital_ids": excl,
        "unavailable_hospital_ids": unavail,
    }
    return upd


@app.post("/api/v1/ai/executions/{execution_id}/replan")
def replan_execution_endpoint(
    execution_id: str,
    body: ExecutionReplanRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    """Run real Phase 7 Dynamic Replanning + OR-Tools CP-SAT for an existing execution.

    Any authenticated user may request an alternative hospital recommendation.
    Persisting a hospital closure (modifying hospital records) remains strictly
    restricted to Administrators and assigned Hospital Administrators.
    """
    from dynamic_replanning.schemas import ReplanningEvent, ReplanningEventType
    from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

    rec = _execution_store.get(execution_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"status": "ERROR", "message": "Execution record not found."})
    if body.persist_hospital_closure:
        _ensure_execution_hospital_action_scope(rec, current_user)

    res = rec.get("result") or {}
    emg_assessment = res.get("emergency_assessment")
    if not emg_assessment:
        return JSONResponse(status_code=422, content={"status": "ERROR", "message": "Execution is missing validated emergency_assessment data."})

    try:
        clean_reviewer = _authoritative_reviewer_id(body.reviewer_id, current_user)
    except Exception as exc:
        return JSONResponse(status_code=403, content={"status": "ERROR", "code": "UNAUTHORIZED_REVIEWER", "message": str(exc)})

    prev_assignments = (((res.get("optimization_result") or {}).get("optimization_result") or {}).get("patient_assignments") or [])
    prev_assigned_hid = prev_assignments[0].get("assigned_hospital_id") if prev_assignments else None
    prev_rec_hid = ((res.get("dispatch_recommendation") or {}).get("recommended_hospital") or {}).get("hospital_id")
    target_excl = (body.excluded_hospital_id or prev_assigned_hid or prev_rec_hid or "").strip().upper()
    if not target_excl:
        return JSONResponse(status_code=422, content={"status": "ERROR", "message": "No hospital specified or previously assigned to exclude."})

    prior_excluded = [str(x).upper() for x in (res.get("excluded_hospital_ids") or [])]
    all_excluded = list(dict.fromkeys([*prior_excluded, target_excl]))

    if body.persist_hospital_closure:
        _execution_store.upsert_hospital_override(target_excl, {"operating_status": "Completely Unavailable"})

    t_start_iso = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()
    _emit(
        execution_id,
        "replanning_started",
        f"Finding another hospital (excluding {', '.join(all_excluded)}).",
        "dynamic_replanning",
        "running",
    )

    try:
        validated_req = PatientDispatchRequest.model_validate(emg_assessment)
        as_of_iso = res.get("as_of_timestamp_utc") or validated_req.request_timestamp_utc.isoformat()
        live_snap = _model_service.generate_live_snapshot(
            as_of_timestamp_utc=as_of_iso,
            max_resource_staleness_minutes=0,
        )
        prev_report_dict = _apply_hospital_overrides(live_snap.model_dump(mode="json"))
        # If prior exclusions existed, reflect them on previous snapshot too
        if prior_excluded:
            prev_report_dict = _exclude_hospitals_in_report(prev_report_dict, prior_excluded, "PRIOR_EXCLUSION")
        upd_report_dict = _exclude_hospitals_in_report(prev_report_dict, all_excluded, body.reason)

        valid_evt_types = {e.value for e in ReplanningEventType}
        evt_type = body.trigger_type.strip().upper()
        if evt_type not in valid_evt_types:
            evt_type = ReplanningEventType.OPERATIONAL_STATUS_CHANGED.value

        evt_id = f"EVT-RP-{execution_id[-6:]}-{uuid4().hex[:6].upper()}"
        prev_opt_id = str(res.get("optimization_id") or f"OPT-{rec['emergency_id']}")
        replan_req = DynamicReplanningRequest(
            previous_optimization_id=prev_opt_id,
            previous_workflow_id=rec["workflow_id"],
            replan_version=int(res.get("replan_version") or 1) + 1,
            previous_report=HospitalIntelligenceReport.model_validate(prev_report_dict),
            updated_report=HospitalIntelligenceReport.model_validate(upd_report_dict),
            previous_requests=[validated_req],
            current_requests=[validated_req],
            external_events=[
                ReplanningEvent(
                    event_id=evt_id,
                    event_type=ReplanningEventType(evt_type),
                    occurred_at_utc=datetime.fromisoformat(as_of_iso.replace("Z", "+00:00")).astimezone(timezone.utc),
                    hospital_id=target_excl,
                    emergency_id=validated_req.emergency_id,
                    details={"reason": body.reason, "reviewer_id": clean_reviewer, "excluded_hospital_ids": all_excluded},
                )
            ],
            reference_timestamp_utc=datetime.fromisoformat(as_of_iso.replace("Z", "+00:00")).astimezone(timezone.utc),
            max_report_age_minutes=0,
            max_resource_staleness_minutes=0,
        )
        rp_env = _adapter.evaluate_dynamic_replanning(replan_req)
        if rp_env.status == "ERROR" or rp_env.data is None:
            raise RuntimeError(rp_env.error.message if rp_env.error else "Dynamic replanning failed.")

        rp_result = rp_env.data.result.model_dump(mode="json")
        new_opt = rp_result.get("updated_optimization_result") or {}
        new_assignments = new_opt.get("patient_assignments") or []
        new_hid = new_assignments[0].get("assigned_hospital_id") if new_assignments else None
        solver_status = new_opt.get("solver_status")
        t_end_iso = datetime.now(timezone.utc).isoformat()
        t_ms = (time.perf_counter() - t0) * 1000.0

        # Create a new linked LangGraph execution if a valid alternative hospital was found!
        new_exec_summary: Optional[Dict[str, Any]] = None
        if new_hid:
            new_exec_id = f"EXEC-{uuid4().hex[:10].upper()}"
            new_wf_id = f"WF-RP-{validated_req.emergency_id}-{uuid4().hex[:6]}"
            new_opt_id = f"OPT-RP-{validated_req.emergency_id}-{uuid4().hex[:6]}"

            # Write filtered report to a temp JSON only for LangGraph node consumption
            import tempfile

            tmp_rep = Path(tempfile.gettempdir()) / f"medora_replan_{new_exec_id}.json"
            tmp_rep.write_text(json.dumps(upd_report_dict), encoding="utf-8")

            from intelligent_dispatch_agent.agent import IntelligentDispatchAgent

            upd_report_obj = HospitalIntelligenceReport.model_validate(upd_report_dict)
            try:
                disp_agent = IntelligentDispatchAgent(phase3_agent=_model_service.agent)
                new_rec = disp_agent.recommend_dispatch(
                    request_input=validated_req,
                    report_source=upd_report_obj,
                    require_constraints_match=False,
                    max_report_age_minutes=0,
                    max_resource_staleness_minutes=0,
                    allow_duplicate=True,
                    raise_on_error=False,
                )
                w_env = _adapter.start_orchestrated_workflow(
                    WorkflowStartRequest(
                        workflow_id=new_wf_id,
                        optimization_id=new_opt_id,
                        raw_requests=[validated_req.model_dump(mode="json")],
                        report_source_path=str(tmp_rep),
                        as_of_timestamp_utc=upd_report_obj.as_of_timestamp_utc,
                        max_report_age_minutes=0,
                        max_resource_staleness_minutes=0,
                        max_approval_pause_minutes=10,
                    )
                )
            finally:
                try:
                    tmp_rep.unlink(missing_ok=True)
                except Exception:
                    pass
            wf_payload = w_env.data.model_dump(mode="json") if w_env.data else None
            _execution_store.create(new_exec_id, validated_req.emergency_id, new_wf_id)
            _execution_store.set_agent_record(
                new_exec_id,
                "emergency_intelligence",
                status="completed",
                input_data=validated_req.model_dump(mode="json"),
                output_data=validated_req.model_dump(mode="json"),
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=0.0,
            )
            _execution_store.set_agent_record(
                new_exec_id,
                "hospital_intelligence",
                status="completed",
                input_data={"as_of_timestamp_utc": as_of_iso, "excluded_hospital_ids": all_excluded},
                processing_details={"replan_from_execution": execution_id, "excluded_hospital_ids": all_excluded},
                output_data={"summary": upd_report_obj.summary.model_dump(mode="json")},
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=t_ms,
            )
            _execution_store.set_agent_record(
                new_exec_id,
                "intelligent_dispatch",
                status="completed",
                input_data={"emergency_id": validated_req.emergency_id, "excluded_hospital_ids": all_excluded},
                output_data=new_rec.model_dump(mode="json"),
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=0.0,
            )
            _execution_store.set_agent_record(
                new_exec_id,
                "resource_optimization",
                status="completed",
                input_data={"optimization_id": new_opt_id, "excluded_hospital_ids": all_excluded},
                processing_details={"ortools_available": True, "pipeline_status": "RECOMMENDED", "solver_status": solver_status, "replan_version": replan_req.replan_version},
                output_data={"pipeline_status": "RECOMMENDED", "optimization_result": new_opt},
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=t_ms,
            )
            wf_interrupted = bool(wf_payload and wf_payload.get("interrupted_for_human_approval"))
            a5_status = "failed" if w_env.status == "ERROR" else ("interrupted" if wf_interrupted else "completed")
            _execution_store.set_agent_record(
                new_exec_id,
                "multi_agent_orchestrator",
                status=a5_status,
                input_data={"workflow_id": new_wf_id, "optimization_id": new_opt_id, "previous_execution_id": execution_id},
                processing_details={
                    "workflow_id": new_wf_id,
                    "interrupted_for_human_approval": wf_interrupted,
                    "langgraph_status": wf_payload.get("pipeline_status") if wf_payload else None,
                    "replan_version": replan_req.replan_version,
                },
                output_data=wf_payload,
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=t_ms,
                error=sanitize_public_text(w_env.error.message) if w_env.status == "ERROR" and w_env.error else None,
            )
            _execution_store.set_agent_record(
                new_exec_id,
                "human_approval_gate",
                status="awaiting_human_approval" if wf_interrupted else ("failed" if w_env.status == "ERROR" else "not_executed"),
                input_data={
                    "workflow_id": new_wf_id,
                    "emergency_id": validated_req.emergency_id,
                    "recommended_hospital_id": new_hid,
                    "excluded_hospital_ids": all_excluded,
                },
                processing_details={
                    "requires_human_approval": True,
                    "interrupted_for_human_approval": wf_interrupted,
                    "assignable_emergency_ids": ((wf_payload or {}).get("human_approval_payload") or {}).get("assignable_emergency_ids") or [validated_req.emergency_id],
                    "automatic_dispatch_performed": False,
                },
                output_data={
                    "status": "AWAITING_HUMAN_APPROVAL" if wf_interrupted else "FAILED",
                    "recommended_hospital_id": new_hid,
                    "excluded_hospital_ids": all_excluded,
                },
                started_at=t_end_iso,
            )
            _execution_store.set_agent_record(
                new_exec_id,
                "dynamic_replanning",
                status="completed",
                input_data={"previous_execution_id": execution_id, "excluded_hospital_ids": all_excluded, "reason": body.reason},
                processing_details={"trigger_event_id": evt_id, "solver_status": solver_status, "replan_version": replan_req.replan_version},
                output_data=rp_result,
                started_at=t_start_iso,
                completed_at=t_end_iso,
                duration_ms=t_ms,
            )
            _execution_store.record_transition(
                new_exec_id,
                "dynamic_replanning",
                "intelligent_dispatch",
                f"Excluded {', '.join(all_excluded)} → Alternative {new_hid} (solver={solver_status})",
            )
            new_final_payload = {
                "execution_id": new_exec_id,
                "previous_execution_id": execution_id,
                "emergency_id": validated_req.emergency_id,
                "workflow_id": new_wf_id,
                "optimization_id": new_opt_id,
                "replan_version": replan_req.replan_version,
                "excluded_hospital_ids": all_excluded,
                "as_of_timestamp_utc": as_of_iso,
                "emergency_assessment": validated_req.model_dump(mode="json"),
                "hospital_intelligence_summary": upd_report_obj.summary.model_dump(mode="json"),
                "ml_model_versions": res.get("ml_model_versions"),
                "dispatch_recommendation": new_rec.model_dump(mode="json"),
                "optimization_result": {"pipeline_status": "RECOMMENDED", "optimization_result": new_opt},
                "replanning_result": rp_result,
                "langgraph_workflow": wf_payload,
                "langgraph_error": sanitize_public_text(w_env.error.message) if w_env.status == "ERROR" and w_env.error else None,
                "requires_human_approval": True,
                "automatic_dispatch_performed": False,
                "is_synthetic_data": True,
            }
            _execution_store.finalize(new_exec_id, "awaiting_human_approval", new_final_payload)
            _sync_execution_to_pg(new_exec_id)
            _execution_store.update_emergency(
                validated_req.emergency_id,
                status="awaiting_human_approval",
                latest_execution_id=new_exec_id,
                latest_workflow_id=new_wf_id,
                latest_optimization_id=new_opt_id,
            )
            new_exec_summary = {
                "execution_id": new_exec_id,
                "workflow_id": new_wf_id,
                "optimization_id": new_opt_id,
                "assigned_hospital_id": new_hid,
                "solver_status": solver_status,
                "approval_status": "pending",
            }
            try:
                tmp_rep.unlink(missing_ok=True)
            except Exception:
                pass

        # Record replanning outcome on the ORIGINAL execution record too (preserving audit trail)
        _execution_store.set_agent_record(
            execution_id,
            "dynamic_replanning",
            status="completed" if new_hid else "failed",
            input_data={"excluded_hospital_ids": all_excluded, "reason": body.reason, "reviewer_id": clean_reviewer},
            processing_details={"trigger_event_id": evt_id, "solver_status": solver_status, "replan_version": replan_req.replan_version, "new_execution_id": new_exec_summary["execution_id"] if new_exec_summary else None},
            output_data=rp_result,
            started_at=t_start_iso,
            completed_at=t_end_iso,
            duration_ms=t_ms,
            error=None if new_hid else "No suitable alternative hospital found with available capacity.",
        )
        _sync_execution_to_pg(execution_id)
        if _pg_persistence.is_configured:
            try:
                _pg_persistence.record_replanning_event(
                    {
                        "event_id": evt_id,
                        "previous_execution_id": execution_id,
                        "new_execution_id": new_exec_summary["execution_id"] if new_exec_summary else None,
                        "previous_workflow_id": rec["workflow_id"],
                        "new_workflow_id": new_exec_summary["workflow_id"] if new_exec_summary else None,
                        "emergency_code": validated_req.emergency_id,
                        "trigger_type": evt_type,
                        "excluded_hospital_codes": all_excluded,
                        "previous_hospital_code": prev_assigned_hid or prev_rec_hid,
                        "new_hospital_code": new_hid,
                        "replan_version": replan_req.replan_version,
                        "replanning_status": rp_result.get("status") or ("REOPTIMIZED_PENDING_HUMAN_APPROVAL" if new_hid else "NO_SUITABLE_ALTERNATIVE"),
                        "solver_status": solver_status,
                        "reviewer_id": clean_reviewer,
                        "reason": body.reason,
                        "change_report": rp_result.get("change_report"),
                        "requires_human_approval": True,
                        "automatic_dispatch_performed": False,
                        "occurred_at_utc": t_end_iso,
                    }
                )
            except Exception:
                if _REQUIRE_PG:
                    raise
        _emit(
            execution_id,
            "replanning_completed" if new_hid else "replanning_no_alternative",
            (
                f"Alternative hospital found: {new_hid} (excluded {', '.join(all_excluded)}). Waiting for approval."
                if new_hid
                else f"No suitable alternative hospital found after excluding {', '.join(all_excluded)}."
            ),
            "dynamic_replanning",
            "completed" if new_hid else "failed",
            {"excluded_hospital_ids": all_excluded, "new_assigned_hospital_id": new_hid, "new_execution_id": new_exec_summary["execution_id"] if new_exec_summary else None},
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "OK" if new_hid else "NO_SUITABLE_ALTERNATIVE",
                "previous_execution_id": execution_id,
                "previous_hospital_id": prev_assigned_hid or prev_rec_hid,
                "excluded_hospital_ids": all_excluded,
                "new_assigned_hospital_id": new_hid,
                "solver_status": solver_status,
                "replanning_status": rp_result.get("status"),
                "change_report": rp_result.get("change_report"),
                "new_execution": new_exec_summary,
                "requires_human_approval": True,
                "automatic_dispatch_performed": False,
            },
        )
    except Exception as exc:
        t_end_iso = datetime.now(timezone.utc).isoformat()
        t_ms = (time.perf_counter() - t0) * 1000.0
        _execution_store.set_agent_record(
            execution_id,
            "dynamic_replanning",
            status="failed",
            input_data={"excluded_hospital_ids": all_excluded, "reason": body.reason},
            started_at=t_start_iso,
            completed_at=t_end_iso,
            duration_ms=t_ms,
            error=str(exc),
        )
        _emit(execution_id, "agent_failure", f"Dynamic replanning failed: {exc}", "dynamic_replanning", "failed")
        return JSONResponse(status_code=500, content={"status": "ERROR", "message": sanitize_public_text(f"{type(exc).__name__}: {exc}")})


@app.post("/api/v1/ai/escalations/{emergency_id}/actions")
def escalation_action(
    emergency_id: str,
    req: EscalationActionRequest,
    x_correlation_id: Optional[str] = Header(default=None),
    current_user: AuthenticatedUser = Depends(require_roles(Role.ADMIN)),
) -> JSONResponse:
    _ = emergency_id
    return _to_http_response(
        _adapter.apply_escalation_action(req, correlation_id=x_correlation_id)
    )


class OrchestrateRequest(BaseModel):
    emergency_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    patient_request: Optional[Dict[str, Any]] = None
    as_of_timestamp_utc: Optional[str] = None
    live_inference: bool = True
    demand_model_version: str = Field(default="v1", max_length=32)
    workflow_id: Optional[str] = None
    optimization_id: Optional[str] = None


def _evaluate_orchestration_replanning(
    *,
    execution_id: str,
    opt_id: str,
    wf_id: str,
    validated_req: PatientDispatchRequest,
    baseline_report: Any,
    current_report: Any,
    batch_report_obj: Any,
    primary_hid: Optional[str],
    demand_ver: str = "v1",
) -> Dict[str, Any]:
    """Run real Phase 7 Dynamic Replanning change detection, ML surge check, and CP-SAT backup evaluation."""
    from dynamic_replanning.reassessment import assess_replanning_need
    from dynamic_replanning.reoptimizer import run_dynamic_replanning
    from dynamic_replanning.schemas import ReplanningEvent, ReplanningEventType
    from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

    prev_opt_res = getattr(batch_report_obj, "optimization_result", None) if batch_report_obj is not None else None
    prev_conflict = getattr(batch_report_obj, "conflict_report", None) if batch_report_obj is not None else None
    prev_esc = getattr(batch_report_obj, "escalation_report", None) if batch_report_obj is not None else None

    # A. Detect real live operational changes (baseline CSV vs live overridden report).
    # Pass conflict_report=None here so static unrelated network notices don't falsely
    # masquerade as a live hospital change when nothing changed for this run.
    live_reassess, live_events = assess_replanning_need(
        reassessment_id=f"REASSESS-LIVE-{execution_id}",
        previous_report=baseline_report,
        updated_report=current_report,
        previous_result=prev_opt_res,
        previous_emergency_ids=[validated_req.emergency_id],
        current_requests=[validated_req],
        conflict_report=None,
        reference_timestamp_utc=current_report.as_of_timestamp_utc,
        max_report_age_minutes=0,
    )
    live_changes_detected = bool(
        live_events
        or live_reassess.diff.newly_unavailable_hospitals
        or live_reassess.diff.has_capacity_reduction
        or live_reassess.diff.has_capacity_increase
        or live_reassess.diff.status_changes
    )
    live_trigger_summary: List[str] = list(live_reassess.reason_codes)

    hosp_by_id = {h.profile.hospital_id: h for h in current_report.hospitals}
    primary_rec = hosp_by_id.get(primary_hid) if primary_hid else None

    # B. Check primary hospital's real XGBoost +3h surge risk
    primary_snapshot: Optional[Dict[str, Any]] = None
    surge_contingency_triggered = False
    primary_dist_km: Optional[float] = None
    if prev_opt_res and prev_opt_res.patient_assignments:
        primary_dist_km = round(float(prev_opt_res.patient_assignments[0].travel_cost), 2)
    if primary_rec is not None:
        fc = primary_rec.forecast_t_plus_3h
        obs = primary_rec.observed_dispatchable_resources
        surge_level = str(fc.advisory_surge_risk_indicator)
        surge_contingency_triggered = bool(
            surge_level in ("HIGH", "CRITICAL")
            or fc.general_forecast_exceeds_operational_cap
            or fc.icu_forecast_exceeds_operational_cap
        )
        primary_snapshot = {
            "hospital_id": primary_rec.profile.hospital_id,
            "hospital_name": primary_rec.profile.hospital_name,
            "city": primary_rec.profile.city,
            "operating_status": primary_rec.dispatch_assessment.operating_status,
            "distance_km": primary_dist_km,
            "open_general_beds": obs.available_general_beds,
            "open_icu_beds": obs.available_icu_beds,
            "open_ventilators": obs.available_ventilators,
            "pred_gen_occ_3h": round(fc.predicted_occupied_general_beds_raw, 2),
            "pred_icu_occ_3h": round(fc.predicted_occupied_icu_beds_raw, 2),
            "pred_er_3h": round(fc.predicted_emergency_arrivals_next_3h_raw, 2),
            "projected_gen_util_pct": round(fc.projected_general_utilization_ratio * 100.0, 1),
            "projected_icu_util_pct": round(fc.projected_icu_utilization_ratio * 100.0, 1),
            "advisory_surge_risk": surge_level,
            "exceeds_gen_cap": bool(fc.general_forecast_exceeds_operational_cap),
            "exceeds_icu_cap": bool(fc.icu_forecast_exceeds_operational_cap),
        }
        if surge_contingency_triggered and "PRIMARY_ML_SURGE_RISK" not in live_trigger_summary:
            live_trigger_summary.append("PRIMARY_ML_SURGE_RISK")

    # C. No primary hospital at all -> honest escalation status
    if not primary_hid or primary_rec is None:
        return {
            "status": "NO_PRIMARY_TO_REPLACE",
            "reason": "No primary hospital met all requirements, so no backup replacement could be compared.",
            "trigger_count": len(live_events),
            "live_changes_detected": live_changes_detected,
            "live_reason_codes": live_trigger_summary,
            "surge_contingency_triggered": False,
            "primary_hospital": None,
            "backup_hospital": None,
            "contingency_available": False,
            "solver_status": "NO_PRIMARY",
            "replan_version": 1,
            "demand_model_version": demand_ver,
            "requires_human_approval": True,
            "automatic_patient_move_performed": False,
            "automatic_hospital_cancellation_performed": False,
            "forecast_used_as_capacity": False,
            "is_synthetic_data": True,
        }

    # D. Run REAL Phase 7 dynamic replanning + OR-Tools CP-SAT excluding primary hospital (contingency test)
    contingency_report_dict = _exclude_hospitals_in_report(
        current_report.model_dump(mode="json"),
        [primary_hid],
        f"CONTINGENCY_TEST_IF_{primary_hid}_UNAVAILABLE",
    )
    contingency_report = HospitalIntelligenceReport.model_validate(contingency_report_dict)
    contingency_evt = ReplanningEvent(
        event_id=f"EVT-CONT-{execution_id[-6:]}",
        event_type=ReplanningEventType.OPERATIONAL_STATUS_CHANGED,
        occurred_at_utc=current_report.as_of_timestamp_utc,
        hospital_id=primary_hid,
        emergency_id=validated_req.emergency_id,
        details={
            "mode": "contingency_evaluation",
            "reason": f"Verify optimal CP-SAT backup if primary hospital {primary_hid} becomes unavailable.",
            "surge_contingency_triggered": surge_contingency_triggered,
            "live_reason_codes": live_trigger_summary,
        },
    )
    rp_res = run_dynamic_replanning(
        previous_report=current_report,
        updated_report=contingency_report,
        previous_requests=[validated_req],
        current_requests=[validated_req],
        previous_result=prev_opt_res,
        previous_conflict=prev_conflict,
        previous_escalation=prev_esc,
        previous_optimization_id=opt_id,
        previous_workflow_id=wf_id,
        replan_version=2,
        reference_timestamp_utc=current_report.as_of_timestamp_utc,
        max_report_age_minutes=0,
        max_resource_staleness_minutes=0,
        external_events=[contingency_evt],
        force_reoptimize=True,
    )

    upd_opt = rp_res.updated_optimization_result
    solver_status = upd_opt.solver_status.value if upd_opt and hasattr(upd_opt.solver_status, "value") else (str(upd_opt.solver_status) if upd_opt else "UNAVAILABLE")
    backup_asn = upd_opt.patient_assignments[0] if (upd_opt and upd_opt.patient_assignments) else None
    backup_snapshot: Optional[Dict[str, Any]] = None
    distance_delta_km: Optional[float] = None
    if backup_asn is not None:
        b_rec = hosp_by_id.get(backup_asn.assigned_hospital_id)
        b_dist = round(float(backup_asn.travel_cost), 2)
        if primary_dist_km is not None:
            distance_delta_km = round(b_dist - primary_dist_km, 2)
        if b_rec is not None:
            bfc = b_rec.forecast_t_plus_3h
            bobs = b_rec.observed_dispatchable_resources
            backup_snapshot = {
                "hospital_id": b_rec.profile.hospital_id,
                "hospital_name": b_rec.profile.hospital_name,
                "city": b_rec.profile.city,
                "operating_status": b_rec.dispatch_assessment.operating_status,
                "distance_km": b_dist,
                "distance_delta_km": distance_delta_km,
                "open_general_beds": bobs.available_general_beds,
                "open_icu_beds": bobs.available_icu_beds,
                "open_ventilators": bobs.available_ventilators,
                "pred_gen_occ_3h": round(bfc.predicted_occupied_general_beds_raw, 2),
                "pred_icu_occ_3h": round(bfc.predicted_occupied_icu_beds_raw, 2),
                "pred_er_3h": round(bfc.predicted_emergency_arrivals_next_3h_raw, 2),
                "projected_gen_util_pct": round(bfc.projected_general_utilization_ratio * 100.0, 1),
                "projected_icu_util_pct": round(bfc.projected_icu_utilization_ratio * 100.0, 1),
                "advisory_surge_risk": str(bfc.advisory_surge_risk_indicator),
            }

    contingency_available = backup_snapshot is not None
    if not contingency_available:
        eval_status = "NO_ALTERNATIVE_AVAILABLE"
        reason = f"Excluding {primary_hid} leaves no backup hospital meeting all medical and bed requirements."
    elif live_changes_detected or surge_contingency_triggered:
        eval_status = "REPLANNING_TRIGGERED_ALTERNATIVE_READY"
        reasons = []
        if live_changes_detected:
            reasons.append(f"{len(live_events)} live hospital change(s) detected")
        if surge_contingency_triggered:
            reasons.append(f"{primary_hid} has {primary_snapshot['advisory_surge_risk']} projected surge risk")
        reason = f"{'; '.join(reasons)}. Backup hospital {backup_snapshot['hospital_id']} verified via OR-Tools CP-SAT."
    else:
        eval_status = "NO_REPLANNING_REQUIRED"
        reason = f"No live closures, capacity drops, or surge alerts on {primary_hid}. Backup hospital {backup_snapshot['hospital_id']} pre-verified via OR-Tools CP-SAT."

    return {
        "status": eval_status,
        "replanning_engine_status": rp_res.status,
        "reason": reason,
        "trigger_count": len(live_events) + (1 if surge_contingency_triggered else 0),
        "live_event_count": len(live_events),
        "live_changes_detected": live_changes_detected,
        "live_reason_codes": live_trigger_summary,
        "live_status_changes": [s.model_dump(mode="json") for s in live_reassess.diff.status_changes],
        "live_newly_unavailable_hospitals": list(live_reassess.diff.newly_unavailable_hospitals),
        "live_capacity_reduction": bool(live_reassess.diff.has_capacity_reduction),
        "live_capacity_increase": bool(live_reassess.diff.has_capacity_increase),
        "surge_contingency_triggered": surge_contingency_triggered,
        "primary_hospital": primary_snapshot,
        "backup_hospital": backup_snapshot,
        "contingency_available": contingency_available,
        "distance_delta_km": distance_delta_km,
        "solver_status": solver_status,
        "replan_version": int(rp_res.version_info.replan_version),
        "idempotency_key": rp_res.version_info.idempotency_key,
        "demand_model_version": demand_ver,
        "change_summary": rp_res.change_report.human_readable_summary if rp_res.change_report else None,
        "note": "Contingency evaluation never changes the primary assignment automatically; use Find Another Hospital to trigger an approved switch.",
        "requires_human_approval": True,
        "automatic_patient_move_performed": False,
        "automatic_hospital_cancellation_performed": False,
        "forecast_used_as_capacity": False,
        "is_synthetic_data": True,
    }


@app.post("/api/v1/ai/orchestrate")
def orchestrate_full_workflow(
    req: OrchestrateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    """Execute the real interconnected multi-agent chain with timestamped events & WS broadcasts.

    Preferred flow: pass ``emergency_id`` referencing an emergency registered via
    ``POST /api/v1/emergencies``; the persisted patient/emergency record is retrieved
    from SQLite before running any agent. Legacy ``patient_request`` dicts remain
    supported for backwards compatibility.
    """
    registered_emg: Optional[Dict[str, Any]] = None
    raw_patient_request: Optional[Dict[str, Any]] = None

    if req.emergency_id is not None:
        registered_emg = _execution_store.get_emergency(req.emergency_id)
        if registered_emg is None:
            return JSONResponse(
                status_code=404,
                content={
                    "status": "ERROR",
                    "code": "EMERGENCY_NOT_REGISTERED",
                    "message": (
                        f"Emergency '{req.emergency_id}' is not registered. "
                        "Submit/register the emergency first via POST /api/v1/emergencies."
                    ),
                },
            )
        raw_patient_request = dict(registered_emg.get("patient_request") or {})
        if not raw_patient_request:
            return JSONResponse(
                status_code=422,
                content={
                    "status": "ERROR",
                    "code": "INVALID_REGISTERED_RECORD",
                    "message": f"Registered emergency '{req.emergency_id}' is missing canonical patient_request data.",
                },
            )
    elif req.patient_request is not None:
        raw_patient_request = dict(req.patient_request)
    else:
        return JSONResponse(
            status_code=422,
            content={
                "status": "ERROR",
                "code": "MISSING_INPUT",
                "message": "Provide either a registered 'emergency_id' or a 'patient_request' payload.",
            },
        )

    demand_ver = (req.demand_model_version or "v1").strip().lower()
    if demand_ver not in ("v1", "v2"):
        return JSONResponse(
            status_code=422,
            content={"status": "ERROR", "code": "INVALID_MODEL_VERSION", "message": f"Unsupported demand_model_version '{req.demand_model_version}'. Use 'v1' or 'v2'."},
        )

    raw_emg_id = str(raw_patient_request.get("emergency_id") or req.emergency_id or f"EMG-{uuid4().hex[:6].upper()}")

    # Guard against accidental duplicate executions when clicking Run AI Coordination repeatedly
    # on an emergency that is already running or awaiting human approval.
    if registered_emg is not None:
        existing_exec = _execution_store.get_latest_execution_for_emergency(raw_emg_id)
        if (
            existing_exec is not None
            and (
                existing_exec.get("status") == "running"
                or (
                    existing_exec.get("approval_status") == "pending"
                    and existing_exec.get("status") == "awaiting_human_approval"
                )
            )
            and not existing_exec.get("needs_reassessment")
        ):
            return JSONResponse(
                status_code=200,
                content={
                    **existing_exec,
                    "reused_existing_execution": True,
                },
            )

    execution_id = f"EXEC-{uuid4().hex[:10].upper()}"
    wf_id = req.workflow_id or f"WF-{raw_emg_id}-{uuid4().hex[:6]}"
    opt_id = req.optimization_id or f"OPT-{raw_emg_id}-{uuid4().hex[:6]}"

    _execution_store.create(execution_id, raw_emg_id, wf_id)
    if registered_emg is not None:
        _execution_store.update_emergency(
            raw_emg_id,
            status="coordinating",
            latest_execution_id=execution_id,
            latest_workflow_id=wf_id,
            latest_optimization_id=opt_id,
            error_message=None,
        )
        _emit(
            execution_id,
            "emergency_retrieved",
            f"Retrieved registered emergency {raw_emg_id} from database (patient={registered_emg.get('patient_id')}"
            + (f", blood_group={registered_emg.get('blood_group')}" if registered_emg.get("blood_group") else "")
            + ").",
        )
    else:
        _emit(execution_id, "emergency_registered", f"Emergency {raw_emg_id} registered for orchestration.")

    # 1. Emergency Intelligence Agent (strict Pydantic clinical input validation)
    t1_start_iso = datetime.now(timezone.utc).isoformat()
    t1 = time.perf_counter()
    _emit(execution_id, "agent_started", "Emergency Intelligence Agent started.", "emergency_intelligence", "running")
    try:
        validated_req = PatientDispatchRequest.model_validate(raw_patient_request)
        t1_end_iso = datetime.now(timezone.utc).isoformat()
        t1_ms = (time.perf_counter() - t1) * 1000.0
        _execution_store.set_agent_record(
            execution_id,
            "emergency_intelligence",
            status="completed",
            input_data=raw_patient_request,
            processing_details={
                "validation_schema": "PatientDispatchRequest",
                "human_clinician_verified": True,
                "llm_diagnosis_used": False,
                "retrieved_from_database": registered_emg is not None,
                "blood_group": registered_emg.get("blood_group") if registered_emg else (raw_patient_request.get("metadata") or {}).get("blood_group"),
            },
            output_data=validated_req.model_dump(mode="json"),
            started_at=t1_start_iso,
            completed_at=t1_end_iso,
            duration_ms=t1_ms,
        )
        _emit(
            execution_id,
            "agent_completed",
            f"Validated {validated_req.emergency_id} (severity={validated_req.clinician_confirmed_severity.value}, specialty={validated_req.required_specialty.value}).",
            "emergency_intelligence",
            "completed",
        )
        _execution_store.record_transition(
            execution_id,
            "emergency_intelligence",
            "hospital_intelligence",
            f"Validated Emergency ({validated_req.emergency_id}, {validated_req.required_specialty.value}, {validated_req.required_bed_type.value})",
        )
    except Exception as exc:
        t1_end_iso = datetime.now(timezone.utc).isoformat()
        t1_ms = (time.perf_counter() - t1) * 1000.0
        _execution_store.set_agent_record(
            execution_id,
            "emergency_intelligence",
            status="failed",
            input_data=raw_patient_request,
            started_at=t1_start_iso,
            completed_at=t1_end_iso,
            duration_ms=t1_ms,
            error=str(exc),
        )
        if registered_emg is not None:
            _execution_store.update_emergency(raw_emg_id, status="failed", error_message=str(exc))
        _emit(execution_id, "agent_failure", f"Emergency validation failed: {exc}", "emergency_intelligence", "failed")
        _execution_store.finalize(execution_id, "failed", {"error": str(exc)})
        return JSONResponse(status_code=422, content=_execution_store.get(execution_id))

    # 2. Hospital Intelligence Agent + ACTUAL 3-model XGBoost inference
    as_of_iso = req.as_of_timestamp_utc or validated_req.request_timestamp_utc.isoformat()
    t2_start_iso = datetime.now(timezone.utc).isoformat()
    t2 = time.perf_counter()
    _emit(execution_id, "agent_started", "Hospital Intelligence Agent started.", "hospital_intelligence", "running")
    _emit(execution_id, "model_inference_started", f"Running 3 XGBoost pipelines at {as_of_iso}.", "hospital_intelligence", "running")
    try:
        from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

        live_overrides = _execution_store.get_hospital_overrides()
        raw_hi_report, hi_meta = _model_service.generate_live_snapshot_with_meta(
            as_of_timestamp_utc=as_of_iso,
            max_resource_staleness_minutes=0,
            hospital_overrides=live_overrides,
        )
        hi_report_dict = _apply_hospital_overrides(raw_hi_report.model_dump(mode="json"))
        hi_report = HospitalIntelligenceReport.model_validate(hi_report_dict)
        t2_end_iso = datetime.now(timezone.utc).isoformat()
        t2_ms = (time.perf_counter() - t2) * 1000.0
        hi_deltas = hi_meta.get("prediction_deltas") or {}
        sample_preds = [
            {
                "hospital_id": h.profile.hospital_id,
                "city": h.profile.city,
                "operating_status": h.dispatch_assessment.operating_status,
                "obs_gen_avail": h.observed_dispatchable_resources.available_general_beds,
                "obs_icu_avail": h.observed_dispatchable_resources.available_icu_beds,
                "obs_vents": h.observed_dispatchable_resources.available_ventilators,
                "pred_gen_occ": round(h.forecast_t_plus_3h.predicted_occupied_general_beds_raw, 2),
                "pred_icu_occ": round(h.forecast_t_plus_3h.predicted_occupied_icu_beds_raw, 2),
                "pred_er_3h": round(h.forecast_t_plus_3h.predicted_emergency_arrivals_next_3h_raw, 2),
                "feature_hash": (hi_deltas.get(h.profile.hospital_id) or {}).get("feature_hash"),
                "override_applied": bool((hi_deltas.get(h.profile.hospital_id) or {}).get("override_applied")),
                "delta_gen_from_prev": ((hi_deltas.get(h.profile.hospital_id) or {}).get("general_beds") or {}).get("delta"),
                "delta_icu_from_prev": ((hi_deltas.get(h.profile.hospital_id) or {}).get("icu_beds") or {}).get("delta"),
                "delta_er_from_prev": ((hi_deltas.get(h.profile.hospital_id) or {}).get("emergency_demand") or {}).get("delta"),
                "surge_risk": h.forecast_t_plus_3h.advisory_surge_risk_indicator,
            }
            for h in hi_report.hospitals[:10]
        ]
        _execution_store.set_agent_record(
            execution_id,
            "hospital_intelligence",
            status="completed",
            input_data={
                "as_of_timestamp_utc": as_of_iso,
                "emergency_id": validated_req.emergency_id,
                "override_adjusted_hospitals": hi_meta.get("override_adjusted_hospitals") or [],
            },
            processing_details={
                "source": "LIVE_XGBOOST",
                "models_executed": ["general_beds", "icu_beds", "emergency_demand"],
                "feature_count": 35,
                "forecast_horizon_hours": 3,
                "predicted_at_utc": hi_meta.get("predicted_at_utc"),
                "inference_duration_ms": hi_meta.get("inference_duration_ms"),
                "forecast_used_as_capacity": False,
                "is_synthetic_data": True,
            },
            output_data={
                "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
                "predicted_at_utc": hi_meta.get("predicted_at_utc"),
                "source": "LIVE_XGBOOST",
                "summary": hi_report.summary.model_dump(mode="json"),
                "sample_predictions": sample_preds,
            },
            started_at=t2_start_iso,
            completed_at=t2_end_iso,
            duration_ms=t2_ms,
        )
        _emit(
            execution_id,
            "model_inference_completed",
            f"XGBoost inference completed across {len(hi_report.hospitals)} hospitals (3 models, 35 features).",
            "hospital_intelligence",
            "completed",
            {"as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat()},
        )
        _emit(
            execution_id,
            "agent_completed",
            f"Hospital Intelligence evaluated {hi_report.summary.eligible_count} eligible / {hi_report.summary.completely_unavailable_count} unavailable hospitals.",
            "hospital_intelligence",
            "completed",
        )
        _execution_store.record_transition(
            execution_id,
            "hospital_intelligence",
            "intelligent_dispatch",
            f"{len(hi_report.hospitals)} hospitals ({hi_report.summary.eligible_count} eligible) + 3 XGBoost forecasts",
        )
    except Exception as exc:
        t2_end_iso = datetime.now(timezone.utc).isoformat()
        t2_ms = (time.perf_counter() - t2) * 1000.0
        _execution_store.set_agent_record(
            execution_id,
            "hospital_intelligence",
            status="failed",
            input_data={"as_of_timestamp_utc": as_of_iso},
            started_at=t2_start_iso,
            completed_at=t2_end_iso,
            duration_ms=t2_ms,
            error=str(exc),
        )
        if registered_emg is not None:
            _execution_store.update_emergency(raw_emg_id, status="failed", error_message=str(exc))
        _emit(execution_id, "agent_failure", f"Hospital Intelligence / ML inference failed: {exc}", "hospital_intelligence", "failed")
        _execution_store.finalize(execution_id, "failed", {"error": str(exc)})
        return JSONResponse(status_code=500, content=_execution_store.get(execution_id))

    # 3. Intelligent Dispatch Agent (reuses Step 2's exact HospitalIntelligenceReport — zero duplicate inference!)
    t3_start_iso = datetime.now(timezone.utc).isoformat()
    t3 = time.perf_counter()
    _emit(execution_id, "agent_started", "Intelligent Dispatch Agent started.", "intelligent_dispatch", "running")
    from intelligent_dispatch_agent.agent import IntelligentDispatchAgent

    try:
        dispatch_agent = IntelligentDispatchAgent(phase3_agent=_model_service.agent)
        rec = dispatch_agent.recommend_dispatch(
            request_input=validated_req,
            report_source=hi_report,
            require_constraints_match=False,
            max_report_age_minutes=0,
            max_resource_staleness_minutes=0,
            allow_duplicate=True,
            raise_on_error=False,
        )
        t3_end_iso = datetime.now(timezone.utc).isoformat()
        t3_ms = (time.perf_counter() - t3) * 1000.0
    except Exception as exc:
        t3_end_iso = datetime.now(timezone.utc).isoformat()
        t3_ms = (time.perf_counter() - t3) * 1000.0
        msg = f"{type(exc).__name__}: {exc}"
        _execution_store.set_agent_record(
            execution_id,
            "intelligent_dispatch",
            status="failed",
            input_data={"emergency_id": validated_req.emergency_id, "hospital_count": len(hi_report.hospitals)},
            started_at=t3_start_iso,
            completed_at=t3_end_iso,
            duration_ms=t3_ms,
            error=msg,
        )
        if registered_emg is not None:
            _execution_store.update_emergency(raw_emg_id, status="failed", error_message=msg)
        _emit(execution_id, "agent_failure", msg, "intelligent_dispatch", "failed")
        _execution_store.finalize(execution_id, "failed", {"error": msg})
        return JSONResponse(status_code=500, content=_execution_store.get(execution_id))

    top_hid = rec.recommended_hospital.hospital_id if rec.recommended_hospital else None
    _execution_store.set_agent_record(
        execution_id,
        "intelligent_dispatch",
        status="completed",
        input_data={
            "emergency_id": validated_req.emergency_id,
            "required_specialty": validated_req.required_specialty.value,
            "required_bed_type": validated_req.required_bed_type.value,
            "requires_icu": validated_req.requires_icu,
            "requires_ventilator": validated_req.requires_ventilator,
            "hospitals_evaluated": len(hi_report.hospitals),
        },
        processing_details={
            "distance_method": "haversine_straight_line_km",
            "medical_compatibility_hard_gate": True,
            "forecast_used_as_capacity": False,
            "demand_model_version_selected": demand_ver,
            "compatible_candidates": (1 if rec.recommended_hospital else 0) + len(rec.alternative_hospitals),
            "rejected_count": len(rec.rejected_hospitals),
        },
        output_data=rec.model_dump(mode="json"),
        started_at=t3_start_iso,
        completed_at=t3_end_iso,
        duration_ms=t3_ms,
    )
    _emit(
        execution_id,
        "hospital_selected" if top_hid else "agent_completed",
        f"Dispatch ranked hospitals: top={top_hid or 'NONE'} ({len(rec.rejected_hospitals)} rejected).",
        "intelligent_dispatch",
        "completed",
        {"recommended_hospital_id": top_hid, "dispatch_status": rec.dispatch_status},
    )
    _execution_store.record_transition(
        execution_id,
        "intelligent_dispatch",
        "resource_optimization",
        f"Ranked candidates (top={top_hid or 'NONE'}, {len(rec.rejected_hospitals)} excluded)",
    )

    # 4. Resource Optimization Engine (Phase 5 OR-Tools CP-SAT; reuses Step 2's exact snapshot)
    t4_start_iso = datetime.now(timezone.utc).isoformat()
    t4 = time.perf_counter()
    _emit(execution_id, "agent_started", "Resource Optimization Engine started.", "resource_optimization", "running")
    from resource_optimization_engine.pipeline import run_batch_dispatch_pipeline

    b_error_msg: Optional[str] = None
    try:
        batch_report_obj = run_batch_dispatch_pipeline(
            optimization_id=opt_id,
            raw_requests=[validated_req.model_dump(mode="json")],
            report_source=hi_report,
            as_of_timestamp_utc=hi_report.as_of_timestamp_utc,
            max_report_age_minutes=0,
            max_resource_staleness_minutes=0,
            phase3_agent=_model_service.agent,
        )
        batch_report = batch_report_obj.model_dump(mode="json")
    except Exception as exc:
        batch_report = None
        b_error_msg = f"{type(exc).__name__}: {exc}"
    t4_end_iso = datetime.now(timezone.utc).isoformat()
    t4_ms = (time.perf_counter() - t4) * 1000.0
    opt_failed = batch_report is None or batch_report.get("pipeline_status") == "COMPONENT_FAILURE_ESCALATED"
    ortools_ok = bool(_adapter.health_check().data and _adapter.health_check().data.ortools_available)
    _execution_store.set_agent_record(
        execution_id,
        "resource_optimization",
        status="failed" if opt_failed else "completed",
        input_data={
            "optimization_id": opt_id,
            "emergency_ids": [validated_req.emergency_id],
            "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
        },
        processing_details={
            "patient_count": 1,
            "hospital_count": len(hi_report.hospitals),
            "ortools_available": ortools_ok,
            "forecast_used_as_capacity": False,
            "demand_model_version_selected": demand_ver,
            "pipeline_status": (batch_report or {}).get("pipeline_status"),
            "stage_outcomes": (batch_report or {}).get("stage_outcomes"),
        },
        output_data=batch_report,
        started_at=t4_start_iso,
        completed_at=t4_end_iso,
        duration_ms=t4_ms,
        error=(
            "OR-Tools native DLL blocked on Windows (WinError 4551 / 127). Stages 1-4 succeeded; run in Linux/Colab/Docker for Stage 5 CP-SAT."
            if (opt_failed and not ortools_ok)
            else b_error_msg
        ),
    )
    _emit(
        execution_id,
        "agent_failure" if opt_failed else "optimization_completed",
        (
            "Optimization escalated: OR-Tools native DLL unavailable on Windows (runs in Linux/Colab/Docker)."
            if opt_failed
            else f"OR-Tools optimization completed ({(batch_report or {}).get('pipeline_status')})."
        ),
        "resource_optimization",
        "failed" if opt_failed else "completed",
    )

    # 5. LangGraph Orchestrator (consumes Step 2's exact live + override-adjusted snapshot via temp file)
    import tempfile

    t5_start_iso = datetime.now(timezone.utc).isoformat()
    t5 = time.perf_counter()
    _emit(execution_id, "agent_started", "LangGraph Multi-Agent Orchestrator started.", "multi_agent_orchestrator", "running")
    _tmp_orch_rep = Path(tempfile.gettempdir()) / f"medora_orch_{execution_id}.json"
    try:
        _tmp_orch_rep.write_text(json.dumps(hi_report.model_dump(mode="json")), encoding="utf-8")
        w_env = _adapter.start_orchestrated_workflow(
            WorkflowStartRequest(
                workflow_id=wf_id,
                optimization_id=opt_id,
                raw_requests=[validated_req.model_dump(mode="json")],
                report_source_path=str(_tmp_orch_rep),
                as_of_timestamp_utc=hi_report.as_of_timestamp_utc,
                max_report_age_minutes=0,
                max_resource_staleness_minutes=0,
                max_approval_pause_minutes=10,
            )
        )
    finally:
        try:
            _tmp_orch_rep.unlink(missing_ok=True)
        except OSError:
            pass
    t5_end_iso = datetime.now(timezone.utc).isoformat()
    t5_ms = (time.perf_counter() - t5) * 1000.0
    wf_payload = w_env.data.model_dump(mode="json") if w_env.data else None
    wf_error_msg: Optional[str] = None
    wf_interrupted = bool((wf_payload or {}).get("interrupted_for_human_approval"))
    if w_env.status == "ERROR" and w_env.error is not None:
        wf_error_msg = sanitize_public_text(w_env.error.message)
        _execution_store.set_agent_record(
            execution_id,
            "multi_agent_orchestrator",
            status="failed",
            input_data={"workflow_id": wf_id, "optimization_id": opt_id, "emergency_id": validated_req.emergency_id},
            processing_details={"code": w_env.error.code, "stage": w_env.error.stage, "langgraph_available": True},
            started_at=t5_start_iso,
            completed_at=t5_end_iso,
            duration_ms=t5_ms,
            error=wf_error_msg,
        )
        _emit(
            execution_id,
            "workflow_unavailable",
            f"LangGraph workflow could not start: {wf_error_msg}",
            "multi_agent_orchestrator",
            "failed",
            details={"code": w_env.error.code, "stage": w_env.error.stage},
        )
    elif wf_payload is not None:
        _execution_store.set_agent_record(
            execution_id,
            "multi_agent_orchestrator",
            status="interrupted" if wf_interrupted else "completed",
            input_data={"workflow_id": wf_id, "optimization_id": opt_id, "emergency_id": validated_req.emergency_id},
            processing_details={
                "workflow_id": wf_id,
                "pipeline_status": wf_payload.get("pipeline_status"),
                "interrupted_for_human_approval": wf_interrupted,
                "consumed_live_step2_snapshot": True,
                "checkpoint_backend": "postgresql" if _USE_PG_CHECKPOINTER else "sqlite",
            },
            output_data={
                "workflow_id": wf_id,
                "pipeline_status": wf_payload.get("pipeline_status"),
                "interrupted_for_human_approval": wf_interrupted,
                "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
            },
            started_at=t5_start_iso,
            completed_at=t5_end_iso,
            duration_ms=t5_ms,
        )
        _execution_store.record_transition(
            execution_id,
            "resource_optimization",
            "multi_agent_orchestrator",
            f"LangGraph workflow {wf_id} ({wf_payload.get('pipeline_status')})",
        )
        _emit(
            execution_id,
            "workflow_started",
            f"LangGraph workflow {wf_id} started ({wf_payload.get('pipeline_status')}).",
            "multi_agent_orchestrator",
            "interrupted" if wf_interrupted else "completed",
        )

    # 6. Human Approval Gate (mandatory checkpoint pause before any dispatch)
    t6_now_iso = datetime.now(timezone.utc).isoformat()
    hap_data = (wf_payload or {}).get("human_approval_payload") or {}
    _execution_store.set_agent_record(
        execution_id,
        "human_approval_gate",
        status="awaiting_human_approval" if wf_interrupted else ("pending" if wf_payload is not None else "failed"),
        input_data={
            "workflow_id": wf_id,
            "emergency_id": validated_req.emergency_id,
            "recommended_hospital_id": top_hid,
            "assignable_emergency_ids": hap_data.get("assignable_emergency_ids") or [],
        },
        processing_details={
            "requires_human_approval": True,
            "automatic_dispatch_performed": False,
            "interrupted_at_checkpoint": wf_interrupted,
        },
        output_data={
            "status": "AWAITING_HUMAN_APPROVAL" if wf_interrupted else ("PENDING_REVIEW" if wf_payload is not None else "WORKFLOW_FAILED"),
            "workflow_id": wf_id,
            "assignable_emergency_ids": hap_data.get("assignable_emergency_ids") or [],
            "recommended_hospital_id": top_hid,
            "requires_human_approval": True,
            "automatic_dispatch_performed": False,
        },
        started_at=t6_now_iso,
        completed_at=None if wf_interrupted else t6_now_iso,
        duration_ms=0.0,
        error=wf_error_msg if wf_payload is None else None,
    )
    _execution_store.record_transition(
        execution_id,
        "multi_agent_orchestrator",
        "human_approval_gate",
        f"Paused for mandatory human approval (recommended={top_hid or 'NONE'})",
    )

    # 7. Dynamic Replanning Agent (Phase 7 change detection + ML surge check + OR-Tools backup evaluation)
    t7_start_iso = datetime.now(timezone.utc).isoformat()
    t7 = time.perf_counter()
    _emit(execution_id, "agent_started", "Dynamic Replanning Agent evaluating changes and backup hospital.", "dynamic_replanning", "running")
    primary_assigned_hid: Optional[str] = None
    if batch_report:
        _opt_assigns = ((batch_report.get("optimization_result") or {}).get("patient_assignments") or [])
        if _opt_assigns:
            primary_assigned_hid = str(_opt_assigns[0].get("assigned_hospital_id") or "") or None
    effective_primary_hid = primary_assigned_hid or top_hid
    replan_eval: Optional[Dict[str, Any]] = None
    try:
        replan_eval = _evaluate_orchestration_replanning(
            execution_id=execution_id,
            opt_id=opt_id,
            wf_id=wf_id,
            validated_req=validated_req,
            baseline_report=raw_hi_report,
            current_report=hi_report,
            batch_report_obj=batch_report_obj if batch_report is not None else None,
            primary_hid=effective_primary_hid,
            demand_ver=demand_ver,
        )
        t7_end_iso = datetime.now(timezone.utc).isoformat()
        t7_ms = (time.perf_counter() - t7) * 1000.0
        rp_backup = replan_eval.get("backup_hospital") or {}
        rp_status_key = str(replan_eval.get("status") or "")
        # While waiting for human approval (Agents 5 & 6 paused), Agent 7 must NOT appear
        # prematurely Completed. Pre-approval contingency data is staged honestly as
        # awaiting_human_approval (if an alert was detected) or not_executed (no trigger yet).
        staged_rp_status = (
            "awaiting_human_approval"
            if (wf_interrupted and rp_status_key == "REPLANNING_TRIGGERED_ALTERNATIVE_READY")
            else ("not_executed" if wf_interrupted else "completed")
        )
        _execution_store.set_agent_record(
            execution_id,
            "dynamic_replanning",
            status=staged_rp_status,
            input_data={
                "emergency_id": validated_req.emergency_id,
                "primary_hospital_id": effective_primary_hid,
                "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
                "override_adjusted_hospitals": hi_meta.get("override_adjusted_hospitals") or [],
            },
            processing_details={
                "mode": "real_change_detection_and_cpsat_contingency",
                "solver_status": replan_eval.get("solver_status"),
                "replan_version": replan_eval.get("replan_version"),
                "live_changes_detected": replan_eval.get("live_changes_detected"),
                "surge_contingency_triggered": replan_eval.get("surge_contingency_triggered"),
                "contingency_available": replan_eval.get("contingency_available"),
                "forecast_used_as_capacity": False,
                "requires_human_approval": True,
            },
            output_data=replan_eval,
            started_at=t7_start_iso,
            completed_at=t7_end_iso,
            duration_ms=t7_ms,
        )
        _execution_store.record_transition(
            execution_id,
            "human_approval_gate",
            "dynamic_replanning",
            f"Primary={effective_primary_hid or 'NONE'} → Backup={rp_backup.get('hospital_id') or 'NONE'} ({rp_status_key}, solver={replan_eval.get('solver_status')})",
        )
        _emit(
            execution_id,
            "replanning_completed" if replan_eval.get("contingency_available") else "replanning_no_alternative",
            (
                f"Dynamic Replanning verified backup hospital {rp_backup.get('hospital_id')} "
                f"({rp_backup.get('distance_km')} km, solver={replan_eval.get('solver_status')})."
                if rp_backup.get("hospital_id")
                else str(replan_eval.get("reason") or "No backup hospital available.")
            ),
            "dynamic_replanning",
            staged_rp_status,
            {
                "replanning_status": rp_status_key,
                "primary_hospital_id": effective_primary_hid,
                "backup_hospital_id": rp_backup.get("hospital_id"),
                "distance_delta_km": replan_eval.get("distance_delta_km"),
                "trigger_count": replan_eval.get("trigger_count"),
            },
        )
    except Exception as exc:
        t7_end_iso = datetime.now(timezone.utc).isoformat()
        t7_ms = (time.perf_counter() - t7) * 1000.0
        rp_err = f"{type(exc).__name__}: {exc}"
        _execution_store.set_agent_record(
            execution_id,
            "dynamic_replanning",
            status="failed",
            input_data={"emergency_id": validated_req.emergency_id, "primary_hospital_id": effective_primary_hid},
            started_at=t7_start_iso,
            completed_at=t7_end_iso,
            duration_ms=t7_ms,
            error=rp_err,
        )
        _emit(execution_id, "agent_failure", f"Dynamic Replanning failed: {rp_err}", "dynamic_replanning", "failed")

    top_h_ml: Optional[Dict[str, Any]] = None
    v2_focus_error: Optional[str] = None
    if demand_ver == "v2" and not _model_service._demand_v2.is_loaded:
        v2_focus_error = "Emergency Demand V2 model artifact is not loaded."
        _execution_store.set_agent_record(
            execution_id,
            "hospital_intelligence",
            status="failed",
            input_data={"as_of_timestamp_utc": as_of_iso, "emergency_id": validated_req.emergency_id, "demand_model_version": demand_ver},
            started_at=t2_start_iso,
            completed_at=datetime.now(timezone.utc).isoformat(),
            duration_ms=t2_ms,
            error=v2_focus_error,
        )
        if registered_emg is not None:
            _execution_store.update_emergency(raw_emg_id, status="failed", error_message=v2_focus_error)
        _emit(execution_id, "agent_failure", v2_focus_error, "hospital_intelligence", "failed")
        _execution_store.finalize(execution_id, "failed", {"error": v2_focus_error})
        return JSONResponse(status_code=503, content=_execution_store.get(execution_id))

    if top_hid:
        for h in hi_report.hospitals:
            if h.profile.hospital_id == top_hid:
                v1_er = round(h.forecast_t_plus_3h.predicted_emergency_arrivals_next_3h_raw, 2)
                v2_er: Optional[float] = None
                v2_hash: Optional[str] = None
                if _model_service._demand_v2.is_loaded:
                    try:
                        v2_resp = _model_service.predict_emergency_demand(
                            as_of_timestamp_utc=hi_report.as_of_timestamp_utc.isoformat(),
                            hospital_id=top_hid,
                            model_version="v2",
                        )
                        v2_row = v2_resp["predictions"][0]
                        v2_er = round(float(v2_row["prediction_raw"]), 2)
                        v2_hash = str(v2_row["feature_hash"])
                    except Exception as exc:
                        v2_er = None
                        v2_focus_error = f"{type(exc).__name__}: {exc}"
                        if demand_ver == "v2":
                            _execution_store.set_agent_record(
                                execution_id,
                                "hospital_intelligence",
                                status="failed",
                                input_data={"as_of_timestamp_utc": as_of_iso, "emergency_id": validated_req.emergency_id, "demand_model_version": demand_ver},
                                started_at=t2_start_iso,
                                completed_at=datetime.now(timezone.utc).isoformat(),
                                duration_ms=t2_ms,
                                error=v2_focus_error,
                            )
                            if registered_emg is not None:
                                _execution_store.update_emergency(raw_emg_id, status="failed", error_message=v2_focus_error)
                            _emit(execution_id, "agent_failure", f"Emergency Demand V2 inference failed: {v2_focus_error}", "hospital_intelligence", "failed")
                            _execution_store.finalize(execution_id, "failed", {"error": v2_focus_error})
                            return JSONResponse(status_code=500, content=_execution_store.get(execution_id))

                selected_er = v2_er if demand_ver == "v2" else v1_er
                selected_ver = "v2_poisson_trend_candidate" if demand_ver == "v2" else "synthetic_xgboost_v1"
                focus_delta = hi_deltas.get(top_hid) or {}
                top_h_ml = {
                    "hospital_id": top_hid,
                    "hospital_name": h.profile.hospital_name,
                    "observed_available_general_beds": h.observed_dispatchable_resources.available_general_beds,
                    "observed_available_icu_beds": h.observed_dispatchable_resources.available_icu_beds,
                    "observed_available_ventilators": h.observed_dispatchable_resources.available_ventilators,
                    "predicted_occupied_general_beds_plus_3h": round(h.forecast_t_plus_3h.predicted_occupied_general_beds_raw, 2),
                    "predicted_occupied_icu_beds_plus_3h": round(h.forecast_t_plus_3h.predicted_occupied_icu_beds_raw, 2),
                    "predicted_emergency_arrivals_next_3h": selected_er,
                    "predicted_emergency_arrivals_v1": v1_er,
                    "predicted_emergency_arrivals_v2": v2_er,
                    "emergency_demand_model_version": selected_ver,
                    "emergency_demand_v2_feature_hash": v2_hash,
                    "emergency_demand_v2_error": v2_focus_error,
                    "feature_hash": focus_delta.get("feature_hash"),
                    "override_applied": bool(focus_delta.get("override_applied")),
                    "previous_predictions": {
                        "general_beds": (focus_delta.get("general_beds") or {}).get("previous"),
                        "icu_beds": (focus_delta.get("icu_beds") or {}).get("previous"),
                        "emergency_demand": (focus_delta.get("emergency_demand") or {}).get("previous"),
                    },
                    "prediction_deltas": {
                        "general_beds": (focus_delta.get("general_beds") or {}).get("delta"),
                        "icu_beds": (focus_delta.get("icu_beds") or {}).get("delta"),
                        "emergency_demand": (focus_delta.get("emergency_demand") or {}).get("delta"),
                    },
                    "predicted_at_utc": hi_meta.get("predicted_at_utc"),
                    "inference_source": "LIVE_XGBOOST",
                    "advisory_surge_risk": h.forecast_t_plus_3h.advisory_surge_risk_indicator,
                }
                break

    # Persist selected demand model version & focus comparison directly on the hospital_intelligence record
    hi_models = ["general_beds", "icu_beds", "emergency_demand_v1"]
    if top_h_ml and top_h_ml.get("predicted_emergency_arrivals_v2") is not None:
        hi_models.append("emergency_demand_v2")
    selected_demand_label = (top_h_ml or {}).get(
        "emergency_demand_model_version",
        "v2_poisson_trend_candidate" if demand_ver == "v2" else "synthetic_xgboost_v1",
    )
    _execution_store.set_agent_record(
        execution_id,
        "hospital_intelligence",
        status="completed",
        input_data={
            "as_of_timestamp_utc": as_of_iso,
            "emergency_id": validated_req.emergency_id,
            "demand_model_version_requested": demand_ver,
            "override_adjusted_hospitals": hi_meta.get("override_adjusted_hospitals") or [],
        },
        processing_details={
            "source": "LIVE_XGBOOST",
            "models_executed": hi_models,
            "feature_count": 35,
            "demand_v2_feature_count": 42 if "emergency_demand_v2" in hi_models else None,
            "emergency_demand_model_version": selected_demand_label,
            "forecast_horizon_hours": 3,
            "predicted_at_utc": hi_meta.get("predicted_at_utc"),
            "inference_duration_ms": hi_meta.get("inference_duration_ms"),
            "forecast_used_as_capacity": False,
            "is_synthetic_data": True,
        },
        output_data={
            "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
            "predicted_at_utc": hi_meta.get("predicted_at_utc"),
            "source": "LIVE_XGBOOST",
            "summary": hi_report.summary.model_dump(mode="json"),
            "sample_predictions": sample_preds,
            "focus_hospital_ml": top_h_ml,
        },
        started_at=t2_start_iso,
        completed_at=t2_end_iso,
        duration_ms=t2_ms,
    )

    # Build hospital-specific enriched comparison linking actual capacity, occupancy, ML forecasts,
    # calculated future availability, and emergency-specific dispatch scores to this execution.
    _disp_dict = rec.model_dump(mode="json")
    _ranked_items = (
        ([_disp_dict["recommended_hospital"]] if isinstance(_disp_dict.get("recommended_hospital"), dict) else [])
        + [a for a in (_disp_dict.get("alternative_hospitals") or []) if isinstance(a, dict)]
    )
    hospital_comparison_enriched = _build_enriched_hospital_comparison(
        _ranked_items,
        hi_report,
        execution_id=execution_id,
        emergency_id=validated_req.emergency_id,
        hi_deltas=hi_deltas,
        predicted_at_utc=hi_meta.get("predicted_at_utc"),
    )

    final_payload = {
        "execution_id": execution_id,
        "emergency_id": validated_req.emergency_id,
        "workflow_id": wf_id,
        "optimization_id": opt_id,
        "as_of_timestamp_utc": hi_report.as_of_timestamp_utc.isoformat(),
        "emergency_assessment": validated_req.model_dump(mode="json"),
        "blood_group": registered_emg.get("blood_group") if registered_emg else (raw_patient_request.get("metadata") or {}).get("blood_group"),
        "requires_oxygen": bool(registered_emg.get("requires_oxygen")) if registered_emg else bool((raw_patient_request.get("metadata") or {}).get("requires_oxygen")),
        "hospital_intelligence_summary": hi_report.summary.model_dump(mode="json"),
        "ml_predictions_focus_hospital": top_h_ml,
        "hospital_comparison_enriched": hospital_comparison_enriched,
        "inference_metadata": {
            "source": "LIVE_XGBOOST",
            "predicted_at_utc": hi_meta.get("predicted_at_utc"),
            "inference_duration_ms": hi_meta.get("inference_duration_ms"),
            "override_adjusted_hospitals": hi_meta.get("override_adjusted_hospitals") or [],
            "hospital_count": hi_meta.get("hospital_count"),
            "is_confirmed_availability": False,
        },
        "ml_model_versions": {
            "general_beds": "synthetic_xgboost_v1",
            "icu_beds": "synthetic_xgboost_v1",
            "emergency_demand": (top_h_ml or {}).get("emergency_demand_model_version", "synthetic_xgboost_v1"),
            "emergency_demand_requested": demand_ver,
            "emergency_demand_v2_available": _model_service._demand_v2.is_loaded,
        },
        "dispatch_recommendation": rec.model_dump(mode="json"),
        "optimization_result": batch_report,
        "dynamic_replanning_evaluation": replan_eval,
        "langgraph_workflow": wf_payload,
        "langgraph_error": wf_error_msg,
        "requires_human_approval": True,
        "automatic_dispatch_performed": False,
        "is_synthetic_data": True,
    }
    _execution_store.finalize(execution_id, "awaiting_human_approval", final_payload)
    _sync_execution_to_pg(execution_id)
    if registered_emg is not None:
        _execution_store.update_emergency(
            raw_emg_id,
            status="awaiting_human_approval",
            latest_execution_id=execution_id,
            latest_workflow_id=wf_id,
            latest_optimization_id=opt_id,
        )
    _emit(
        execution_id,
        "approval_required",
        f"Workflow {wf_id} paused at Human Approval Gate (top match: {top_hid or 'NONE'}).",
    )
    return JSONResponse(status_code=200, content=_execution_store.get(execution_id))


@app.get("/api/v1/ai/db-health")
def ai_db_health_endpoint(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    """Real Supabase PostgreSQL SELECT 1 + AI table counts (never exposes credentials)."""
    health = _pg_persistence.health_check()
    code = 200 if health.get("connected") else 503
    return JSONResponse(status_code=code, content={"status": "OK" if code == 200 else "UNAVAILABLE", "database": health})


@app.get("/api/v1/ai/persistence/executions")
def pg_list_executions_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _pg_persistence.list_executions(limit=limit) if _pg_persistence.is_configured else []
    return JSONResponse(status_code=200, content={"source": "supabase_postgresql" if _pg_persistence.is_configured else "unconfigured", "items": items, "total": len(items)})


@app.get("/api/v1/ai/persistence/forecasts")
def pg_list_forecasts_endpoint(
    hospital_id: Optional[str] = Query(default=None),
    model_name: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _pg_persistence.list_forecasts(hospital_code=hospital_id, model_name=model_name, limit=limit) if _pg_persistence.is_configured else []
    return JSONResponse(status_code=200, content={"source": "supabase_postgresql" if _pg_persistence.is_configured else "unconfigured", "items": items, "total": len(items)})


@app.get("/api/v1/ai/persistence/replanning-events")
def pg_list_replanning_endpoint(
    emergency_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    items = _pg_persistence.list_replanning_events(emergency_code=emergency_id, limit=limit) if _pg_persistence.is_configured else []
    return JSONResponse(status_code=200, content={"source": "supabase_postgresql" if _pg_persistence.is_configured else "unconfigured", "items": items, "total": len(items)})


@app.get("/api/v1/ai/persistence/status")
def persistence_status_endpoint(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    _ = current_user
    """Report actual durable storage backends (no credentials exposed)."""
    ckpt_count = _checkpointer.count_checkpoints() if hasattr(_checkpointer, "count_checkpoints") else None
    pg_health = _pg_persistence.health_check()
    return JSONResponse(
        status_code=200,
        content={
            "status": "OK",
            "execution_store": {
                "backend": "sqlite+supabase_postgresql" if pg_health.get("connected") else "sqlite",
                "db_path": str(_execution_store._db_path),
            },
            "langgraph_checkpointer": {
                "backend": type(_checkpointer).__name__,
                "durable_across_restart": type(_checkpointer).__name__ != "MemorySaver",
                "checkpoint_count": ckpt_count,
                "db_path": str(CHECKPOINT_DB_PATH) if type(_checkpointer).__name__ == "PersistentSQLiteSaver" else "<supabase-postgresql>",
            },
            "supabase_postgresql": pg_health,
        },
    )


@app.get("/api/v1/ai/validation/ml")
def ml_validation_report(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    if not ML_VALIDATION_PATH.is_file():
        return {"status": "ERROR", "message": "ml_validation_report.json not found."}
    return json.loads(ML_VALIDATION_PATH.read_text(encoding="utf-8"))


@app.get("/api/v1/ai/validation/benchmarks")
def benchmark_report(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    if not BENCHMARK_PATH.is_file():
        return {"status": "ERROR", "message": "phase8_benchmark_report.json not found."}
    return json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))


class WhatIfPredictionRequest(BaseModel):
    hospital_id: str = Field(default="H023", min_length=1, max_length=32)
    as_of_timestamp_utc: str = Field(default="2025-06-29T20:00:00Z")
    general_occupancy_pct: float = Field(ge=0.0, le=100.0)
    icu_occupancy_pct: float = Field(ge=0.0, le=100.0)
    emergency_arrivals_per_hour: int = Field(ge=0, le=100)
    sync_lags_and_rolling: bool = Field(default=True)


@app.post("/api/v1/ai/predictions/simulate")
def simulate_predictions(
    req: WhatIfPredictionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    """Run real 3-model XGBoost what-if inference on modified hospital inputs."""
    import pandas as pd

    from hospital_intelligence_agent.config import EXPECTED_FEATURES
    from hospital_intelligence_agent.data_loader import slice_as_of
    from hospital_intelligence_agent.feature_builder import build_inference_features

    try:
        agent = _model_service.agent
        cutoff = slice_as_of(
            agent.datasets,
            as_of_timestamp_utc=req.as_of_timestamp_utc,
            max_resource_staleness_minutes=0,
        )
        features_df = build_inference_features(cutoff)
        matches = features_df.loc[features_df["hospital_id"] == req.hospital_id]
        if matches.empty:
            return JSONResponse(
                status_code=404,
                content={"status": "ERROR", "message": f"Hospital '{req.hospital_id}' not found."},
            )

        base_row = matches.iloc[0].copy()
        gen_cap = int(base_row["operational_general_beds"])
        icu_cap = int(base_row["operational_icu_beds"])

        sim_row = base_row.copy()
        gen_occ = int(round(gen_cap * (req.general_occupancy_pct / 100.0)))
        icu_occ = int(round(icu_cap * (req.icu_occupancy_pct / 100.0)))
        er_hr = int(req.emergency_arrivals_per_hour)

        sim_row["occupied_general_beds"] = gen_occ
        sim_row["available_general_beds"] = max(0, gen_cap - gen_occ)
        sim_row["occupied_icu_beds"] = icu_occ
        sim_row["available_icu_beds"] = max(0, icu_cap - icu_occ)
        sim_row["emergency_arrivals"] = er_hr
        sim_row["emergency_ward_occupancy"] = max(0, int(round(er_hr * 1.4)))

        if req.sync_lags_and_rolling:
            sim_row["gen_occ_lag1"] = float(gen_occ)
            sim_row["gen_occ_lag3"] = float(gen_occ)
            sim_row["gen_occ_lag24"] = float(gen_occ)
            sim_row["gen_occ_roll6_including_t"] = float(gen_occ)
            sim_row["gen_occ_roll24_including_t"] = float(gen_occ)
            sim_row["icu_occ_lag1"] = float(icu_occ)
            sim_row["icu_occ_lag3"] = float(icu_occ)
            sim_row["icu_occ_lag24"] = float(icu_occ)
            sim_row["icu_occ_roll6_including_t"] = float(icu_occ)
            sim_row["icu_occ_roll24_including_t"] = float(icu_occ)
            sim_row["previous_hour_arrivals"] = er_hr
            sim_row["previous_3_hour_arrivals"] = er_hr * 3
            sim_row["previous_24_hour_arrivals"] = er_hr * 24
            sim_row["cardiac_cases"] = max(0, int(round(er_hr * 0.25)))
            sim_row["trauma_cases"] = max(0, int(round(er_hr * 0.25)))
            sim_row["respiratory_cases"] = max(0, int(round(er_hr * 0.20)))
            sim_row["neurological_cases"] = max(0, int(round(er_hr * 0.15)))
            sim_row["other_emergency_cases"] = max(
                0,
                er_hr
                - (
                    sim_row["cardiac_cases"]
                    + sim_row["trauma_cases"]
                    + sim_row["respiratory_cases"]
                    + sim_row["neurological_cases"]
                ),
            )

        both_df = pd.DataFrame([base_row, sim_row]).reset_index(drop=True)[EXPECTED_FEATURES]
        preds = agent.model_registry.predict_all(both_df)

        return JSONResponse(
            status_code=200,
            content={
                "status": "OK",
                "hospital_id": req.hospital_id,
                "as_of_timestamp_utc": str(cutoff.as_of_timestamp_utc.isoformat()),
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "is_what_if_simulation": True,
                "is_synthetic_data": True,
                "forecast_used_as_capacity": False,
                "operational_capacity": {"general_beds": gen_cap, "icu_beds": icu_cap},
                "baseline": {
                    "inputs": {
                        "occupied_general_beds": int(base_row["occupied_general_beds"]),
                        "occupied_icu_beds": int(base_row["occupied_icu_beds"]),
                        "emergency_arrivals": int(base_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(base_row["previous_24_hour_arrivals"]),
                    },
                    "predictions": {
                        "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[0]), 2),
                        "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[0]), 2),
                        "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[0]), 2),
                    },
                },
                "scenario": {
                    "inputs": {
                        "occupied_general_beds": int(sim_row["occupied_general_beds"]),
                        "available_general_beds": int(sim_row["available_general_beds"]),
                        "occupied_icu_beds": int(sim_row["occupied_icu_beds"]),
                        "available_icu_beds": int(sim_row["available_icu_beds"]),
                        "emergency_arrivals": int(sim_row["emergency_arrivals"]),
                        "previous_24_hour_arrivals": int(sim_row["previous_24_hour_arrivals"]),
                    },
                    "predictions": {
                        "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[1]), 2),
                        "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[1]), 2),
                        "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[1]), 2),
                    },
                },
                "deltas": {
                    "general_beds_occupied_plus_3h": round(float(preds.general_beds_raw[1] - preds.general_beds_raw[0]), 2),
                    "icu_beds_occupied_plus_3h": round(float(preds.icu_beds_raw[1] - preds.icu_beds_raw[0]), 2),
                    "emergency_arrivals_next_3h": round(float(preds.emergency_demand_raw[1] - preds.emergency_demand_raw[0]), 2),
                },
            },
        )
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"status": "ERROR", "message": f"{type(exc).__name__}: {exc}"},
        )
