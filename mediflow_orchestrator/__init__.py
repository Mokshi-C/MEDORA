"""MediFlow AI — Phase 6 LangGraph Multi-Agent Orchestrator."""
<<<<<<< HEAD
import os
import sys

if sys.platform == "win32" and os.environ.get("MEDORA_ALLOW_PYARROW") != "1":
    # Prevent optional pyarrow (21.x in Anaconda) Abseil/Protobuf DLLs from colliding
    # with OR-Tools 9.15 CP-SAT native DLLs on Windows. Zero impact on Linux/Docker/Colab.
    sys.modules.setdefault("pyarrow", None)

=======
>>>>>>> origin/integration
from .checkpoint import (
    DuplicateWorkflowExecutionError,
    WorkflowExecutionRegistry,
    create_dev_checkpointer,
    deserialize_workflow_state,
    load_checkpoint_snapshot,
    load_orchestrated_report,
    make_thread_config,
    save_checkpoint_snapshot,
    save_orchestrated_report,
    serialize_workflow_state,
)
from .graph import (
    NODE_NAMES,
    build_mediflow_graph,
    resume_workflow,
    route_after_emergency_intelligence,
    route_after_hospital_intelligence,
    route_after_human_approval,
    route_after_intelligent_dispatch,
    route_after_resource_optimization,
    start_workflow,
)
from .nodes import (
    ClockFn,
    InterruptFn,
    OrchestratorDependencies,
    SolverFn,
    make_nodes,
)
from .state import (
    ApprovalFreshnessCheckResult,
    HumanApprovalDecision,
    HumanApprovalDecisionType,
    HumanApprovalPayload,
    InvalidHumanApprovalError,
    MediFlowWorkflowState,
    NodeAuditEntry,
    OrchestratedDispatchReport,
    OrchestratedPipelineStatus,
    Phase4AdvisoryRankingSummary,
    SCHEMA_VERSION,
    StaleApprovalDataError,
    WorkflowStateError,
    build_initial_workflow_state,
    check_approval_resume_freshness,
    validate_human_decision_against_assignments,
)

__all__ = [
    "ApprovalFreshnessCheckResult",
    "ClockFn",
    "DuplicateWorkflowExecutionError",
    "HumanApprovalDecision",
    "HumanApprovalDecisionType",
    "HumanApprovalPayload",
    "InterruptFn",
    "InvalidHumanApprovalError",
    "MediFlowWorkflowState",
    "NODE_NAMES",
    "NodeAuditEntry",
    "OrchestratedDispatchReport",
    "OrchestratedPipelineStatus",
    "OrchestratorDependencies",
    "Phase4AdvisoryRankingSummary",
    "SCHEMA_VERSION",
    "SolverFn",
    "StaleApprovalDataError",
    "WorkflowExecutionRegistry",
    "WorkflowStateError",
    "build_initial_workflow_state",
    "build_mediflow_graph",
    "check_approval_resume_freshness",
    "create_dev_checkpointer",
    "deserialize_workflow_state",
    "load_checkpoint_snapshot",
    "load_orchestrated_report",
    "make_nodes",
    "make_thread_config",
    "resume_workflow",
    "route_after_emergency_intelligence",
    "route_after_hospital_intelligence",
    "route_after_human_approval",
    "route_after_intelligent_dispatch",
    "route_after_resource_optimization",
    "save_checkpoint_snapshot",
    "save_orchestrated_report",
    "serialize_workflow_state",
    "start_workflow",
    "validate_human_decision_against_assignments",
]
