"""Phase 9: Framework-Agnostic Reference Adapter (Member 2 Backend -> Member 1 AI Engine).

Demonstrates the exact typed boundary for calling Phases 3–8 through the
``integration_contract`` DTOs without importing FastAPI, SQLAlchemy, PostgreSQL,
Supabase, React, or WebSockets. Member 2 wraps these calls inside REST handlers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from uuid import uuid4

from dynamic_replanning.change_detector import EventDeduplicator
from dynamic_replanning.reoptimizer import run_dynamic_replanning
from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from intelligent_dispatch_agent.agent import IntelligentDispatchAgent
from mediflow_orchestrator.checkpoint import (
    DuplicateWorkflowExecutionError,
    WorkflowExecutionRegistry,
)
from mediflow_orchestrator.graph import (
    build_mediflow_graph,
    resume_workflow,
    start_workflow,
)
from mediflow_orchestrator.nodes import OrchestratorDependencies
from mediflow_orchestrator.state import (
    HumanApprovalPayload,
    OrchestratedDispatchReport,
    build_initial_workflow_state,
)
from resource_optimization_engine.escalation import (
    InvalidEscalationTransitionError,
    UnauthorizedReviewerError,
    record_human_escalation_action,
)
from resource_optimization_engine.pipeline import run_batch_dispatch_pipeline
from resource_optimization_engine.schemas import OptimizationResult

from .schemas import (
    AIErrorCode,
    APIErrorDetail,
    APIResponseEnvelope,
    BatchDispatchOptimizationRequest,
    BatchDispatchResponse,
    DynamicReplanningRequest,
    ERROR_HTTP_STATUS_MAP,
    EscalationActionRequest,
    EscalationActionResponse,
    HealthCheckResponse,
    HospitalIntelligenceQueryRequest,
    HospitalIntelligenceResponse,
    ReplanningResponse,
    SingleDispatchRecommendationRequest,
    SingleDispatchResponse,
    WorkflowResumeApprovalRequest,
    WorkflowStartRequest,
    WorkflowStatusResponse,
)

SolverFn = Callable[..., Any]


def _make_error(
    code: AIErrorCode,
    message: str,
    stage: Optional[str] = None,
    retryable: bool = False,
    request_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
) -> APIResponseEnvelope[Any]:
    return APIResponseEnvelope(
        request_id=request_id or f"req-{uuid4().hex[:12]}",
        correlation_id=correlation_id,
        status="ERROR",
        error=APIErrorDetail(
            code=code,
            message=message,
            http_status=ERROR_HTTP_STATUS_MAP[code],
            stage=stage,
            retryable=retryable,
        ),
        timestamp_utc=datetime.now(timezone.utc),
    )


class MediFlowAIEngineAdapter:
    """Thin contract adapter delegating exclusively to existing Phase 3–8 APIs."""

    def __init__(
        self,
        phase3_agent: Optional[HospitalIntelligenceAgent] = None,
        solver_fn: Optional[SolverFn] = None,
        workflow_registry: Optional[WorkflowExecutionRegistry] = None,
        event_deduplicator: Optional[EventDeduplicator] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self._phase3_agent = phase3_agent
        self._solver_fn = solver_fn
        self._workflow_registry = workflow_registry or WorkflowExecutionRegistry()
        self._event_deduplicator = event_deduplicator or EventDeduplicator()
        self._checkpointer = checkpointer
        self._compiled_graph: Optional[Any] = None

    def _get_phase3_agent(self) -> HospitalIntelligenceAgent:
        if self._phase3_agent is None:
            self._phase3_agent = HospitalIntelligenceAgent()
        return self._phase3_agent

    def _get_compiled_graph(self) -> Any:
        if self._compiled_graph is None:
            deps = OrchestratorDependencies(
                phase3_agent=self._phase3_agent,
                solver_fn=self._solver_fn,
            )
            self._compiled_graph = build_mediflow_graph(
                deps=deps,
                checkpointer=self._checkpointer,
            )
        return self._compiled_graph

    def health_check(self, correlation_id: Optional[str] = None) -> APIResponseEnvelope[HealthCheckResponse]:
        ortools_ok = False
        try:
            from resource_optimization_engine.solver import solve_optimization  # noqa: F401

            ortools_ok = True
        except Exception:
            pass

        langgraph_ok = False
        try:
            from langgraph.graph import StateGraph  # noqa: F401

            langgraph_ok = True
        except Exception:
            pass

        models_count = (
            len(self._phase3_agent.model_registry.metadata) if self._phase3_agent is not None else 3
        )
        return APIResponseEnvelope(
            correlation_id=correlation_id,
            status="OK",
            data=HealthCheckResponse(
                ortools_available=ortools_ok,
                langgraph_available=langgraph_ok,
                models_loaded_count=models_count,
            ),
        )

    def get_hospital_intelligence(
        self,
        req: HospitalIntelligenceQueryRequest,
        report_source_path: Optional[Path] = None,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[HospitalIntelligenceResponse]:
        try:
            if report_source_path is not None:
                from intelligent_dispatch_agent.phase3_bridge import load_and_validate_phase3_report

                report = load_and_validate_phase3_report(report_source_path)
            else:
                report = self._get_phase3_agent().generate_snapshot(
                    as_of_timestamp_utc=req.as_of_timestamp_utc,
                    constraints=req.constraints,
                    max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                )
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status="OK",
                data=HospitalIntelligenceResponse(report=report),
                warnings=list(report.safety_notices),
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.DATA_STALE_OR_INVALID,
                str(exc),
                stage="hospital_intelligence",
                correlation_id=correlation_id,
            )

    def recommend_single_dispatch(
        self,
        req: SingleDispatchRecommendationRequest,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[SingleDispatchResponse]:
        try:
            agent = IntelligentDispatchAgent(phase3_agent=self._phase3_agent)
            report = agent.recommend_dispatch(
                request_input=req.patient_request,
                report_source=req.report_source_path,
                require_constraints_match=req.require_constraints_match,
                max_report_age_minutes=req.max_report_age_minutes,
                max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                travel_time_minutes_by_hospital=req.travel_time_minutes_by_hospital,
                travel_time_verified_road_network=req.travel_time_verified_road_network,
                allow_duplicate=req.allow_duplicate,
                raise_on_error=False,
            )
            env_status = "ESCALATED" if report.escalation_required else "OK"
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status=env_status,
                data=SingleDispatchResponse(recommendation=report),
                warnings=list(report.warnings),
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.COMPONENT_FAILURE,
                str(exc),
                stage="intelligent_dispatch",
                correlation_id=correlation_id,
            )

    def run_batch_optimization(
        self,
        req: BatchDispatchOptimizationRequest,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[BatchDispatchResponse]:
        try:
            report = run_batch_dispatch_pipeline(
                optimization_id=req.optimization_id,
                raw_requests=req.requests,
                report_source=req.report_source_path,
                as_of_timestamp_utc=req.as_of_timestamp_utc,
                optimization_objective=req.optimization_objective,
                max_optimization_time_seconds=req.max_optimization_time_seconds,
                max_report_age_minutes=req.max_report_age_minutes,
                max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                phase3_agent=self._phase3_agent,
                solver_fn=self._solver_fn,
            )
            env_status = "ESCALATED" if report.escalation_required else "OK"
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status=env_status,
                data=BatchDispatchResponse(report=report),
                warnings=list(report.warnings),
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.COMPONENT_FAILURE,
                str(exc),
                stage="batch_optimization",
                correlation_id=correlation_id,
            )

    def start_orchestrated_workflow(
        self,
        req: WorkflowStartRequest,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[WorkflowStatusResponse]:
        try:
            init_state = build_initial_workflow_state(
                workflow_id=req.workflow_id,
                optimization_id=req.optimization_id,
                raw_requests=req.raw_requests,
                as_of_timestamp_utc=req.as_of_timestamp_utc,
                report_source_path=req.report_source_path,
                optimization_objective=req.optimization_objective,
                max_optimization_time_seconds=req.max_optimization_time_seconds,
                max_report_age_minutes=req.max_report_age_minutes,
                max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                max_approval_pause_minutes=req.max_approval_pause_minutes,
                include_phase4_ranking_context=req.include_phase4_ranking_context,
            )
            result = start_workflow(self._get_compiled_graph(), init_state, registry=self._workflow_registry)
            interrupted = "__interrupt__" in result
            payload = (
                HumanApprovalPayload.model_validate(result["__interrupt__"][0].value)
                if interrupted
                else None
            )
            final_rec = (
                OrchestratedDispatchReport.model_validate(result["final_recommendation"])
                if result.get("final_recommendation")
                else None
            )
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status="INTERRUPTED" if interrupted else "OK",
                data=WorkflowStatusResponse(
                    workflow_id=req.workflow_id,
                    pipeline_status="AWAITING_HUMAN_APPROVAL"
                    if interrupted
                    else result.get("pipeline_status", "INITIALIZED"),
                    interrupted_for_human_approval=interrupted,
                    human_approval_payload=payload,
                    final_recommendation=final_rec,
                ),
                warnings=list(result.get("warnings", [])),
            )
        except DuplicateWorkflowExecutionError as exc:
            return _make_error(
                AIErrorCode.DUPLICATE_WORKFLOW_ID,
                str(exc),
                stage="workflow_start",
                correlation_id=correlation_id,
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.COMPONENT_FAILURE,
                str(exc),
                stage="workflow_start",
                correlation_id=correlation_id,
            )

    def resume_orchestrated_workflow(
        self,
        req: WorkflowResumeApprovalRequest,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[WorkflowStatusResponse]:
        try:
            result = resume_workflow(
                self._get_compiled_graph(),
                req.workflow_id,
                req.decision.model_dump(mode="json"),
                registry=self._workflow_registry,
            )
            interrupted = "__interrupt__" in result
            payload = (
                HumanApprovalPayload.model_validate(result["__interrupt__"][0].value)
                if interrupted
                else None
            )
            final_rec = (
                OrchestratedDispatchReport.model_validate(result["final_recommendation"])
                if result.get("final_recommendation")
                else None
            )
            effective_status = (
                "AWAITING_HUMAN_APPROVAL"
                if interrupted
                else (
                    final_rec.pipeline_status
                    if final_rec is not None
                    else result.get("pipeline_status", "REASSESSMENT_REQUIRED")
                )
            )
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status="INTERRUPTED" if interrupted else "OK",
                data=WorkflowStatusResponse(
                    workflow_id=req.workflow_id,
                    pipeline_status=effective_status,
                    interrupted_for_human_approval=interrupted,
                    human_approval_payload=payload,
                    final_recommendation=final_rec,
                ),
                warnings=list(result.get("warnings", [])),
            )
        except UnauthorizedReviewerError as exc:
            return _make_error(
                AIErrorCode.UNAUTHORIZED_REVIEWER,
                str(exc),
                stage="human_approval",
                correlation_id=correlation_id,
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.INVALID_HUMAN_APPROVAL,
                str(exc),
                stage="human_approval",
                correlation_id=correlation_id,
            )

    def evaluate_dynamic_replanning(
        self,
        req: DynamicReplanningRequest,
        previous_result: Optional[OptimizationResult] = None,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[ReplanningResponse]:
        try:
            result = run_dynamic_replanning(
                previous_report=req.previous_report,
                updated_report=req.updated_report,
                previous_requests=req.previous_requests,
                current_requests=req.current_requests,
                previous_result=previous_result,
                previous_optimization_id=req.previous_optimization_id,
                previous_workflow_id=req.previous_workflow_id,
                replan_version=req.replan_version,
                max_replanning_cycles=req.max_replanning_cycles,
                reference_timestamp_utc=req.reference_timestamp_utc,
                max_report_age_minutes=req.max_report_age_minutes,
                max_resource_staleness_minutes=req.max_resource_staleness_minutes,
                optimization_objective=req.optimization_objective,
                max_optimization_time_seconds=req.max_optimization_time_seconds,
                external_events=req.external_events,
                deduplicator=self._event_deduplicator,
                solver_fn=self._solver_fn,
                force_reoptimize=req.force_reoptimize,
            )
            env_status = (
                "OK"
                if result.status in ("NO_REOPTIMIZATION_NEEDED", "DUPLICATE_EVENT_IGNORED")
                else "ESCALATED"
            )
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status=env_status,
                data=ReplanningResponse(result=result),
                warnings=list(result.warnings),
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.COMPONENT_FAILURE,
                str(exc),
                stage="dynamic_replanning",
                correlation_id=correlation_id,
            )

    def apply_escalation_action(
        self,
        req: EscalationActionRequest,
        correlation_id: Optional[str] = None,
    ) -> APIResponseEnvelope[EscalationActionResponse]:
        """Apply human escalation transition using Phase 5's exact real signature."""
        try:
            updated = record_human_escalation_action(
                record=req.record,
                new_status=req.new_status,
                reviewer_id=req.reviewer_id,
                reviewer_note=req.reviewer_note,
                timestamp_utc=req.timestamp_utc,
            )
            return APIResponseEnvelope(
                correlation_id=correlation_id,
                status="OK",
                data=EscalationActionResponse(updated_record=updated),
            )
        except UnauthorizedReviewerError as exc:
            return _make_error(
                AIErrorCode.UNAUTHORIZED_REVIEWER,
                str(exc),
                stage="escalation_action",
                correlation_id=correlation_id,
            )
        except InvalidEscalationTransitionError as exc:
            return _make_error(
                AIErrorCode.INVALID_ESCALATION_TRANSITION,
                str(exc),
                stage="escalation_action",
                correlation_id=correlation_id,
            )
        except Exception as exc:
            return _make_error(
                AIErrorCode.COMPONENT_FAILURE,
                str(exc),
                stage="escalation_action",
                correlation_id=correlation_id,
            )
