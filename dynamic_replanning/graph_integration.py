"""Phase 7 Step 7.6: LangGraph Integration Bridge for Dynamic Replanning.

Connects ``dynamic_replanning`` with Phase 6's ``MediFlowWorkflowState`` cleanly:
- Bounded loop guard (``max_replanning_cycles``) prevents infinite replanning loops.
- Uses event ID deduplication and workflow versioning (``{wf_id}__v{n}``).
- Preserves prior optimization/conflict/escalation audit metadata and forces
  re-entry through human approval — NEVER auto-dispatches or moves patients.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Literal, Mapping, Optional, Sequence

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from resource_optimization_engine.conflict_handler import ResourceConflictReport
from resource_optimization_engine.escalation import EscalationReport
from resource_optimization_engine.schemas import OptimizationResult

from .change_detector import EventDeduplicator
from .reoptimizer import SolverFn, run_dynamic_replanning
from .schemas import ReplanningEvent


def should_trigger_replanning(
    state: Mapping[str, Any],
    max_replanning_cycles: int = 2,
) -> Literal["dynamic_replan", "final_recommendation"]:
    """Conditional router deciding whether to replan or finalize without looping forever."""
    reassess_needed = bool(state.get("reassessment_required", False))
    current_count = int(state.get("reassessment_count", 0))
    if reassess_needed and current_count <= max_replanning_cycles:
        return "dynamic_replan"
    return "final_recommendation"


def make_replanning_node(
    solver_fn: Optional[SolverFn] = None,
    deduplicator: Optional[EventDeduplicator] = None,
    max_replanning_cycles: int = 2,
) -> Callable[[Dict[str, Any]], Dict[str, Any]]:
    """Build a LangGraph-compatible node executing Step 7.1–7.5 replanning on state."""

    def dynamic_replan_node(state: Dict[str, Any]) -> Dict[str, Any]:
        prev_report = HospitalIntelligenceReport.model_validate(state["hospital_intelligence_report"])
        upd_report = HospitalIntelligenceReport.model_validate(
            state.get("updated_hospital_intelligence_report") or state["hospital_intelligence_report"]
        )
        prev_reqs = [PatientDispatchRequest.model_validate(r) for r in state.get("validated_requests", [])]
        cur_reqs = [
            PatientDispatchRequest.model_validate(r)
            for r in (state.get("updated_validated_requests") or state.get("validated_requests", []))
        ]
        prev_res = (
            OptimizationResult.model_validate(state["optimization_result"])
            if state.get("optimization_result")
            else None
        )
        prev_conflict = (
            ResourceConflictReport.model_validate(state["conflict_report"])
            if state.get("conflict_report")
            else None
        )
        prev_esc = (
            EscalationReport.model_validate(state["escalation_report"])
            if state.get("escalation_report")
            else None
        )
        ext_events = [
            ReplanningEvent.model_validate(e) for e in state.get("pending_replanning_events", [])
        ]

        next_version = int(state.get("reassessment_count", 0)) + 1
        result = run_dynamic_replanning(
            previous_report=prev_report,
            updated_report=upd_report,
            previous_requests=prev_reqs,
            current_requests=cur_reqs,
            previous_result=prev_res,
            previous_conflict=prev_conflict,
            previous_escalation=prev_esc,
            previous_optimization_id=str(state.get("optimization_id", "OPT-V1")),
            previous_workflow_id=str(state.get("workflow_id", "WF-V1")),
            replan_version=next_version + 1,
            max_replanning_cycles=max_replanning_cycles,
            reference_timestamp_utc=upd_report.as_of_timestamp_utc,
            max_report_age_minutes=int(state.get("max_report_age_minutes", 0)),
            max_resource_staleness_minutes=int(state.get("max_resource_staleness_minutes", 0)),
            external_events=ext_events,
            deduplicator=deduplicator,
            solver_fn=solver_fn,
            generated_at_utc=datetime.now(timezone.utc),
        )

        update: Dict[str, Any] = {
            "replanning_result": result.model_dump(mode="json"),
            "reassessment_count": next_version,
            "reassessment_required": False,
            "human_approval_required": True,
            "warnings": list(result.warnings),
            "pending_replanning_events": [],
        }
        if result.status == "REOPTIMIZED_PENDING_HUMAN_APPROVAL" and result.updated_optimization_result is not None:
            update.update(
                {
                    "hospital_intelligence_report": upd_report.model_dump(mode="json"),
                    "as_of_timestamp_utc": upd_report.as_of_timestamp_utc.isoformat(),
                    "validated_requests": [r.model_dump(mode="json") for r in cur_reqs],
                    "optimization_id": result.version_info.new_optimization_id,
                    "optimization_request": result.updated_optimization_request.model_dump(mode="json")
                    if result.updated_optimization_request
                    else None,
                    "constraint_report": result.updated_constraint_report.model_dump(mode="json")
                    if result.updated_constraint_report
                    else None,
                    "optimization_result": result.updated_optimization_result.model_dump(mode="json"),
                    "conflict_report": result.updated_conflict_report.model_dump(mode="json")
                    if result.updated_conflict_report
                    else None,
                    "escalation_report": result.updated_escalation_report.model_dump(mode="json")
                    if result.updated_escalation_report
                    else None,
                    "pipeline_status": "AWAITING_HUMAN_APPROVAL",
                }
            )
        elif result.status == "STALE_DATA_REJECTED":
            update["pipeline_status"] = "DATA_STALE_ESCALATED"
        elif result.status == "MAX_REPLANNING_CYCLES_EXCEEDED":
            update["pipeline_status"] = "ESCALATED_EXTERNAL"
        return update

    return dynamic_replan_node
