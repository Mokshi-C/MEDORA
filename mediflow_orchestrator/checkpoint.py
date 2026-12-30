"""Phase 6 Step 6.6: Checkpointing, Serialization & Duplicate-Execution Guards.

Provides development-grade checkpointing helpers (no PostgreSQL / backend DB —
that belongs to Member 2):
- Lazy ``create_dev_checkpointer()`` returning LangGraph's ``MemorySaver``.
- ``WorkflowExecutionRegistry`` preventing duplicate execution of identical
  ``workflow_id`` runs unless explicitly invoked as a new version / reassessment.
- Strict JSON serialization/deserialization helpers for checkpoint state and
  ``OrchestratedDispatchReport`` (refusing writes inside ``mediflow_output/``).
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from .state import MediFlowWorkflowState, OrchestratedDispatchReport, WorkflowStateError


class DuplicateWorkflowExecutionError(WorkflowStateError):
    """Raised when an already-started workflow_id is submitted again without a new version."""


class WorkflowExecutionRegistry:
    """Thread-safe in-memory duplicate-execution guard for ``workflow_id`` runs.

    Development-only guard matching ``MemorySaver`` scope; production durable
    locking belongs in Member 2's database layer.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: Dict[str, str] = {}

    def register(self, workflow_id: str, status: str = "STARTED") -> None:
        cleaned = workflow_id.strip()
        if not cleaned:
            raise WorkflowStateError("workflow_id must be non-empty.")
        with self._lock:
            if cleaned in self._seen:
                raise DuplicateWorkflowExecutionError(
                    f"Duplicate workflow execution blocked: workflow_id='{cleaned}' "
                    f"is already registered (status={self._seen[cleaned]}). "
                    "Use a new workflow_id or explicit reassessment/resume API."
                )
            self._seen[cleaned] = status

    def update_status(self, workflow_id: str, status: str) -> None:
        with self._lock:
            self._seen[workflow_id.strip()] = status

    def is_registered(self, workflow_id: str) -> bool:
        with self._lock:
            return workflow_id.strip() in self._seen

    def get_status(self, workflow_id: str) -> Optional[str]:
        with self._lock:
            return self._seen.get(workflow_id.strip())

    def registered_ids(self) -> Set[str]:
        with self._lock:
            return set(self._seen.keys())


def create_dev_checkpointer() -> Any:
    """Lazily construct LangGraph's in-memory ``MemorySaver`` checkpointer."""
    from langgraph.checkpoint.memory import MemorySaver

    return MemorySaver()


<<<<<<< HEAD
def create_persistent_checkpointer(
    sqlite_path: Path | str,
    *,
    postgres_url: Optional[str] = None,
    require_postgres: bool = False,
    ssl_ca_path: Optional[Path | str] = None,
    run_postgres_setup: bool = False,
) -> Any:
    """Construct a durable LangGraph checkpointer (PostgreSQL when configured, else SQLite).

    - When ``postgres_url`` uses ``postgresql+pg8000://`` (recommended on Windows where
      ``psycopg-binary`` may be blocked by Application Control), returns the pure-Python
      ``Pg8000CheckpointSaver`` (does NOT run ``setup()`` unless ``run_postgres_setup=True``).
    - Otherwise uses ``langgraph-checkpoint-postgres`` ``PostgresSaver`` when installed.
    - Never silently falls back to SQLite when ``postgres_url`` is explicitly supplied
      or ``require_postgres=True``.
    """
    if postgres_url or require_postgres:
        if not postgres_url:
            raise WorkflowStateError(
                "require_postgres=True but LANGGRAPH_POSTGRES_URL / DATABASE_URL is not configured."
            )
        if postgres_url.strip().startswith("postgresql+pg8000://"):
            from .pg8000_checkpointer import Pg8000CheckpointSaver

            saver = Pg8000CheckpointSaver.from_conn_string(
                postgres_url,
                ssl_ca_path=ssl_ca_path,
            )
            if run_postgres_setup:
                saver.setup()
            return saver
        try:
            from langgraph.checkpoint.postgres import PostgresSaver  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL LangGraph checkpointer requested, but 'langgraph-checkpoint-postgres' "
                "is not installed. Refusing to fall back silently to SQLite."
            ) from exc
        saver = PostgresSaver.from_conn_string(postgres_url)
        if run_postgres_setup and hasattr(saver, "setup"):
            saver.setup()
        return saver

    from .sqlite_checkpointer import PersistentSQLiteSaver

    return PersistentSQLiteSaver(sqlite_path)


=======
>>>>>>> origin/integration
def make_thread_config(workflow_id: str) -> Dict[str, Dict[str, str]]:
    """Build standard LangGraph checkpointer ``configurable`` thread config."""
    cleaned = workflow_id.strip()
    if not cleaned:
        raise WorkflowStateError("workflow_id must be non-empty.")
    return {"configurable": {"thread_id": cleaned}}


def serialize_workflow_state(state: MediFlowWorkflowState) -> str:
    """Validate JSON-serializability and encode ``MediFlowWorkflowState`` to JSON."""
    return json.dumps(dict(state), indent=2, default=_reject_non_json)


def _reject_non_json(obj: Any) -> Any:
    raise TypeError(
        f"Workflow state must remain strictly JSON-serializable for checkpointing; "
        f"got non-serializable value of type {type(obj).__name__}."
    )


def deserialize_workflow_state(payload: str) -> MediFlowWorkflowState:
    """Decode and structurally check a serialized workflow state snapshot."""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise WorkflowStateError("Serialized workflow state must be a JSON object.")
    for required_key in ("workflow_id", "optimization_id", "pipeline_status"):
        if required_key not in data or not data[required_key]:
            raise WorkflowStateError(
                f"Serialized workflow state missing required key: '{required_key}'."
            )
    return data  # type: ignore[return-value]


def save_checkpoint_snapshot(
    state: MediFlowWorkflowState,
    output_path: Path,
) -> Path:
    """Write a JSON checkpoint snapshot outside ``mediflow_output/``."""
    target = Path(output_path).resolve()
    if "mediflow_output" in {p.lower() for p in target.parts}:
        raise ValueError(
            f"Refusing to write checkpoint snapshot inside read-only mediflow_output/: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_workflow_state(state), encoding="utf-8")
    return target


def load_checkpoint_snapshot(input_path: Path) -> MediFlowWorkflowState:
    """Load a previously saved JSON checkpoint snapshot."""
    source = Path(input_path)
    if not source.is_file():
        raise FileNotFoundError(f"Checkpoint snapshot not found: {source}")
    return deserialize_workflow_state(source.read_text(encoding="utf-8"))


def save_orchestrated_report(
    report: OrchestratedDispatchReport,
    output_path: Path,
) -> Path:
    """Persist a Pydantic-validated ``OrchestratedDispatchReport`` outside ``mediflow_output/``."""
    if not isinstance(report, OrchestratedDispatchReport):
        raise TypeError(
            f"Expected OrchestratedDispatchReport, got {type(report).__name__}."
        )
    validated = OrchestratedDispatchReport.model_validate(report.model_dump(mode="python"))
    target = Path(output_path).resolve()
    if "mediflow_output" in {p.lower() for p in target.parts}:
        raise ValueError(
            f"Refusing to write orchestrated report inside read-only mediflow_output/: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(validated.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    return target


def load_orchestrated_report(input_path: Path) -> OrchestratedDispatchReport:
    """Load and validate an ``OrchestratedDispatchReport`` from JSON."""
    source = Path(input_path)
    if not source.is_file():
        raise FileNotFoundError(f"Orchestrated report not found: {source}")
    return OrchestratedDispatchReport.model_validate_json(source.read_text(encoding="utf-8"))


def build_resume_metadata(
    workflow_id: str,
    resumed_at_utc: Optional[datetime] = None,
) -> Tuple[str, str]:
    """Return normalized ``(workflow_id, resumed_at_iso_utc)`` audit tuple."""
    ts = resumed_at_utc if resumed_at_utc is not None else datetime.now(timezone.utc)
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("resumed_at_utc must be timezone-aware UTC.")
    return workflow_id.strip(), ts.astimezone(timezone.utc).isoformat()


__all__ = [
    "DuplicateWorkflowExecutionError",
    "WorkflowExecutionRegistry",
    "build_resume_metadata",
    "create_dev_checkpointer",
<<<<<<< HEAD
    "create_persistent_checkpointer",
=======
>>>>>>> origin/integration
    "deserialize_workflow_state",
    "load_checkpoint_snapshot",
    "load_orchestrated_report",
    "make_thread_config",
    "save_checkpoint_snapshot",
    "save_orchestrated_report",
    "serialize_workflow_state",
]
