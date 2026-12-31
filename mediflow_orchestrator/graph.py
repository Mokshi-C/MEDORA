"""Phase 6 Step 6.4 & 6.6: LangGraph StateGraph Construction & Routing.

Wires all eight deterministic MediFlow nodes into a checkpointable LangGraph
``StateGraph`` with strict conditional routing, human-approval ``interrupt()`` /
``Command(resume=...)``, and loop-bounded reassessment routing back to
``hospital_intelligence`` when paused availability becomes stale.

Workflow topology:
    START -> emergency_intelligence
      |-- (INVALID_BATCH)                -> final_recommendation -> END
      |-- (valid requests >= 1)          -> hospital_intelligence
            |-- (error / stale)          -> escalation -> human_approval -> final_recommendation -> END
            |-- (fresh report)           -> intelligent_dispatch
                  |-- (error)            -> escalation -> human_approval -> final_recommendation -> END
                  |-- (request built)    -> resource_optimization
                        |-- (fail/stale/timeout) -> escalation -> human_approval -> final_recommendation -> END
                        |-- (result ok)          -> resource_conflict_analysis
                                                 -> escalation
                                                 -> human_approval (interrupt / resume)
                                                      |-- (REASSESSMENT_REQUIRED & count <= max) -> hospital_intelligence
                                                      |-- (otherwise)                            -> final_recommendation -> END

All LangGraph imports are lazy so routing functions and pure-Python node tests
run cleanly even where Windows Application Control blocks compiled transitive
binaries (``uuid-utils``, ``meteorjson``).
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from .checkpoint import (
    WorkflowExecutionRegistry,
    create_dev_checkpointer,
    make_thread_config,
)
from .nodes import OrchestratorDependencies, make_nodes
from .state import MediFlowWorkflowState

NODE_NAMES = (
    "emergency_intelligence",
    "hospital_intelligence",
    "intelligent_dispatch",
    "resource_optimization",
    "resource_conflict_analysis",
    "escalation",
    "human_approval",
    "final_recommendation",
)


def route_after_emergency_intelligence(
    state: MediFlowWorkflowState,
) -> Literal["hospital_intelligence", "final_recommendation"]:
    if state.get("pipeline_status") == "INVALID_BATCH" or not state.get("validated_requests"):
        return "final_recommendation"
    return "hospital_intelligence"


def route_after_hospital_intelligence(
    state: MediFlowWorkflowState,
) -> Literal["intelligent_dispatch", "escalation"]:
    if state.get("error_stage") == "hospital_intelligence" or not state.get("hospital_intelligence_report"):
        return "escalation"
    return "intelligent_dispatch"


def route_after_intelligent_dispatch(
    state: MediFlowWorkflowState,
) -> Literal["resource_optimization", "escalation"]:
    if state.get("error_stage") == "intelligent_dispatch" or not state.get("optimization_request"):
        return "escalation"
    return "resource_optimization"


def route_after_resource_optimization(
    state: MediFlowWorkflowState,
) -> Literal["resource_conflict_analysis", "escalation"]:
    if (
        state.get("error_stage") == "resource_optimization"
        or not state.get("optimization_result")
        or state.get("pipeline_status")
        in (
            "DATA_STALE_ESCALATED",
            "SOLVER_TIMEOUT_ESCALATED",
            "COMPONENT_FAILURE_ESCALATED",
        )
    ):
        return "escalation"
    return "resource_conflict_analysis"


def route_after_human_approval(
    state: MediFlowWorkflowState,
    max_reassessments: int = 2,
) -> Literal["hospital_intelligence", "final_recommendation"]:
    if (
        state.get("reassessment_required", False)
        and state.get("pipeline_status") == "REASSESSMENT_REQUIRED"
        and int(state.get("reassessment_count", 0)) <= max_reassessments
    ):
        return "hospital_intelligence"
    return "final_recommendation"


def build_mediflow_graph(
    deps: Optional[OrchestratorDependencies] = None,
    checkpointer: Optional[Any] = None,
) -> Any:
    """Build and compile the 8-node MediFlow LangGraph ``StateGraph``."""
    from langgraph.graph import END, START, StateGraph

    d = deps if deps is not None else OrchestratorDependencies()
    nodes = make_nodes(d)
    cp = checkpointer if checkpointer is not None else create_dev_checkpointer()

    graph = StateGraph(MediFlowWorkflowState)
    for name in NODE_NAMES:
        graph.add_node(name, nodes[name])

    graph.add_edge(START, "emergency_intelligence")
    graph.add_conditional_edges(
        "emergency_intelligence",
        route_after_emergency_intelligence,
        {
            "hospital_intelligence": "hospital_intelligence",
            "final_recommendation": "final_recommendation",
        },
    )
    graph.add_conditional_edges(
        "hospital_intelligence",
        route_after_hospital_intelligence,
        {
            "intelligent_dispatch": "intelligent_dispatch",
            "escalation": "escalation",
        },
    )
    graph.add_conditional_edges(
        "intelligent_dispatch",
        route_after_intelligent_dispatch,
        {
            "resource_optimization": "resource_optimization",
            "escalation": "escalation",
        },
    )
    graph.add_conditional_edges(
        "resource_optimization",
        route_after_resource_optimization,
        {
            "resource_conflict_analysis": "resource_conflict_analysis",
            "escalation": "escalation",
        },
    )
    graph.add_edge("resource_conflict_analysis", "escalation")
    graph.add_edge("escalation", "human_approval")
    graph.add_conditional_edges(
        "human_approval",
        lambda st: route_after_human_approval(st, max_reassessments=d.max_reassessments),
        {
            "hospital_intelligence": "hospital_intelligence",
            "final_recommendation": "final_recommendation",
        },
    )
    graph.add_edge("final_recommendation", END)

    return graph.compile(checkpointer=cp)


def start_workflow(
    compiled_graph: Any,
    initial_state: MediFlowWorkflowState,
    registry: Optional[WorkflowExecutionRegistry] = None,
) -> Any:
    """Invoke a compiled LangGraph workflow with duplicate ``workflow_id`` protection."""
    workflow_id = initial_state["workflow_id"]
    if registry is not None:
        registry.register(workflow_id, status="RUNNING")
    config = make_thread_config(workflow_id)
    result = compiled_graph.invoke(initial_state, config=config)
    if registry is not None:
        registry.update_status(workflow_id, str(result.get("pipeline_status", "PAUSED")))
    return result


def resume_workflow(
    compiled_graph: Any,
    workflow_id: str,
    human_decision_payload: dict[str, Any],
    registry: Optional[WorkflowExecutionRegistry] = None,
) -> Any:
    """Resume a paused ``human_approval`` interrupt using LangGraph ``Command(resume=...)``."""
    from langgraph.types import Command

    cp = getattr(compiled_graph, "checkpointer", None)
    if cp is not None and hasattr(cp, "clear_failed_resume_writes"):
        try:
            cp.clear_failed_resume_writes(workflow_id)
        except Exception:
            pass

    config = make_thread_config(workflow_id)
    result = compiled_graph.invoke(Command(resume=human_decision_payload), config=config)
    if registry is not None:
        registry.update_status(workflow_id, str(result.get("pipeline_status", "RESUMED")))
    return result


__all__ = [
    "NODE_NAMES",
    "build_mediflow_graph",
    "resume_workflow",
    "route_after_emergency_intelligence",
    "route_after_hospital_intelligence",
    "route_after_human_approval",
    "route_after_intelligent_dispatch",
    "route_after_resource_optimization",
    "start_workflow",
]
