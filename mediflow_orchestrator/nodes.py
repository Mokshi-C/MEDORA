"""Phase 6 Step 6.3 & 6.5: Eight Deterministic LangGraph Node Wrappers.

Every node is a thin, auditable wrapper reusing existing Phase 3, 4, and 5
public APIs without duplicating domain logic or modifying Phases 1-5:

1. ``emergency_intelligence``       — Reuses ``pipeline._quarantine_requests`` & ``PatientDispatchRequest``.
2. ``hospital_intelligence``        — Reuses ``load_and_validate_phase3_report`` / ``validate_report_freshness``
                                      or injected ``HospitalIntelligenceAgent.generate_snapshot``.
3. ``intelligent_dispatch``         — Reuses ``batch_builder.build_optimization_request_from_phase4``
                                      + optional read-only Phase 4 ``rank_compatible_hospitals`` advisory context.
4. ``resource_optimization``        — Reuses ``build_resource_constraints`` + injectable ``solver_fn``
                                      (lazy OR-Tools default so pure-Python callers never hit WinError 4551).
5. ``resource_conflict_analysis``   — Reuses ``conflict_handler.analyze_resource_conflicts``.
6. ``escalation``                   — Reuses ``escalation.build_escalation_report`` (or builds structured
                                      human escalation summary when an earlier stage failed/timed out/went stale).
7. ``human_approval``               — Calls LangGraph ``interrupt(payload)`` (or injected ``interrupt_fn``),
                                      re-validates freshness on resume, blocks stale approvals (routing to
                                      reassessment), and enforces human-only reviewer identity.
8. ``final_recommendation``         — Emits strictly validated ``OrchestratedDispatchReport`` with all safety flags.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.schemas import HospitalIntelligenceReport

from intelligent_dispatch_agent.compatibility import evaluate_medical_compatibility
from intelligent_dispatch_agent.distance import calculate_hospital_distances
from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    InvalidHospitalReportError,
    Phase3IntegrationError,
    StaleHospitalReportError,
    consume_phase3_report,
    load_and_validate_phase3_report,
    validate_report_freshness,
)
from intelligent_dispatch_agent.ranking import rank_compatible_hospitals
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import (
    ResourceConflictReport,
    analyze_resource_conflicts,
)
from resource_optimization_engine.escalation import (
    EscalationReport,
    EscalationStatus,
    build_escalation_report,
    record_human_escalation_action,
)
from resource_optimization_engine.pipeline import RejectedBatchRequest, _quarantine_requests
from resource_optimization_engine.resource_constraints import (
    ResourceConstraintReport,
    build_resource_constraints,
)
from resource_optimization_engine.schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
)

from .state import (
    DEFAULT_MAX_APPROVAL_PAUSE_MINUTES,
    HumanApprovalDecision,
    HumanApprovalDecisionType,
    HumanApprovalPayload,
    InvalidHumanApprovalError,
    MediFlowWorkflowState,
    NodeAuditEntry,
    OrchestratedDispatchReport,
    OrchestratedPipelineStatus,
    Phase4AdvisoryRankingSummary,
    StaleApprovalDataError,
    check_approval_resume_freshness,
    validate_human_decision_against_assignments,
)

SolverFn = Callable[[OptimizationRequest, ResourceConstraintReport], OptimizationResult]
InterruptFn = Callable[[Dict[str, Any]], Any]
ClockFn = Callable[[], datetime]


def _default_solver_fn(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
) -> OptimizationResult:
    """Lazy wrapper so local pure-Python callers never load OR-Tools DLLs."""
    from resource_optimization_engine.solver import solve_optimization

    return solve_optimization(request, constraint_report=constraint_report)


def _default_interrupt_fn(payload: Dict[str, Any]) -> Any:
    """Lazy wrapper calling LangGraph's native ``interrupt()``."""
    from langgraph.types import interrupt

    return interrupt(payload)


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc_iso(value: Optional[str]) -> Optional[datetime]:
    if value is None:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Expected timezone-aware ISO timestamp, got: {value!r}")
    return dt.astimezone(timezone.utc)


@dataclass
class OrchestratorDependencies:
    """Injectable dependencies for clean local mocking and Colab real integration."""

    phase3_agent: Optional[HospitalIntelligenceAgent] = None
    solver_fn: Optional[SolverFn] = None
    interrupt_fn: Optional[InterruptFn] = None
    clock_fn: ClockFn = _default_clock
    max_reassessments: int = 2

    def get_phase3_agent(self) -> HospitalIntelligenceAgent:
        if self.phase3_agent is None:
            self.phase3_agent = HospitalIntelligenceAgent()
        return self.phase3_agent

    def get_solver_fn(self) -> SolverFn:
        return self.solver_fn if self.solver_fn is not None else _default_solver_fn

    def get_interrupt_fn(self) -> InterruptFn:
        return self.interrupt_fn if self.interrupt_fn is not None else _default_interrupt_fn


def _audit(
    node_name: str,
    status: str,
    started: datetime,
    t0: float,
    message: str,
    clock_fn: ClockFn,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    completed = clock_fn().astimezone(timezone.utc)
    if completed < started:
        completed = started
    entry = NodeAuditEntry(
        node_name=node_name,
        status=status,  # type: ignore[arg-type]
        started_at_utc=started,
        completed_at_utc=completed,
        duration_ms=round(max(0.0, (time.monotonic() - t0) * 1000.0), 3),
        message=message,
        details=details or {},
    )
    return entry.model_dump(mode="json")


def _err(stage: str, exc_type: str, detail: str) -> Dict[str, Any]:
    return {"stage": stage, "error_type": exc_type, "detail": detail}


def make_nodes(deps: Optional[OrchestratorDependencies] = None) -> Dict[str, Callable[[MediFlowWorkflowState], Dict[str, Any]]]:
    """Create all eight LangGraph node callables bound to ``deps``."""
    d = deps if deps is not None else OrchestratorDependencies()

    # 1. Emergency Intelligence Node
    def emergency_intelligence_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        raw_requests = state.get("raw_requests", [])
        if not raw_requests:
            msg = "Empty batch: zero emergency requests submitted."
            return {
                "validated_requests": [],
                "rejected_requests": [],
                "pipeline_status": "INVALID_BATCH",
                "error_stage": "emergency_intelligence",
                "human_approval_required": True,
                "errors": [_err("emergency_intelligence", "INVALID_BATCH", msg)],
                "warnings": [f"INVALID_BATCH: {msg}"],
                "node_audit_log": [_audit("emergency_intelligence", "FAILED", started, t0, msg, d.clock_fn)],
            }

        valid_reqs, rejected_reqs = _quarantine_requests(raw_requests)
        warn_list: List[str] = []
        if rejected_reqs:
            warn_list.append(
                f"QUARANTINED_REQUESTS:{len(rejected_reqs)} invalid/duplicate request(s) quarantined."
            )

        if not valid_reqs:
            msg = f"All {len(raw_requests)} request(s) failed validation or were duplicates."
            return {
                "validated_requests": [],
                "rejected_requests": [r.model_dump(mode="json") for r in rejected_reqs],
                "pipeline_status": "INVALID_BATCH",
                "error_stage": "emergency_intelligence",
                "human_approval_required": True,
                "errors": [_err("emergency_intelligence", "INVALID_BATCH", msg)],
                "warnings": [*warn_list, f"INVALID_BATCH: {msg}"],
                "node_audit_log": [_audit("emergency_intelligence", "FAILED", started, t0, msg, d.clock_fn)],
            }

        # Resolve reference as_of timestamp if omitted.
        as_of_iso = state.get("as_of_timestamp_utc")
        if not as_of_iso:
            as_of_iso = max(r.request_timestamp_utc for r in valid_reqs).isoformat()

        msg = f"Validated {len(valid_reqs)} request(s); quarantined {len(rejected_reqs)}."
        return {
            "validated_requests": [r.model_dump(mode="json") for r in valid_reqs],
            "rejected_requests": [r.model_dump(mode="json") for r in rejected_reqs],
            "as_of_timestamp_utc": as_of_iso,
            "error_stage": None,
            "warnings": warn_list,
            "node_audit_log": [_audit("emergency_intelligence", "PASS", started, t0, msg, d.clock_fn)],
        }

    # 2. Hospital Intelligence Node
    def hospital_intelligence_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        as_of_dt = _parse_utc_iso(state.get("as_of_timestamp_utc"))
        max_report_age = int(state.get("max_report_age_minutes", DEFAULT_MAX_REPORT_AGE_MINUTES))
        max_res_age = int(state.get("max_resource_staleness_minutes", DEFAULT_MAX_RESOURCE_STALENESS_MINUTES))
        report_source_path = state.get("report_source_path")
        existing_raw = state.get("hospital_intelligence_report")

        try:
            if report_source_path:
                report = load_and_validate_phase3_report(report_source_path)
            elif existing_raw is not None and not state.get("reassessment_required", False):
                report = load_and_validate_phase3_report(existing_raw)
            else:
                report = d.get_phase3_agent().generate_snapshot(
                    as_of_timestamp_utc=as_of_dt,
                    constraints=None,
                    max_resource_staleness_minutes=max_res_age,
                )

            if as_of_dt is None:
                as_of_dt = report.as_of_timestamp_utc
            freshness = validate_report_freshness(
                report=report,
                reference_timestamp_utc=as_of_dt,
                max_report_age_minutes=max_report_age,
                max_resource_staleness_minutes=max_res_age,
            )
            msg = f"Validated {len(report.hospitals)} hospitals as of {report.as_of_timestamp_utc.isoformat()}."
            return {
                "hospital_intelligence_report": report.model_dump(mode="json"),
                "freshness": freshness.model_dump(mode="json"),
                "provenance": report.data_provenance.model_dump(mode="json"),
                "as_of_timestamp_utc": report.as_of_timestamp_utc.isoformat(),
                "error_stage": None,
                "reassessment_required": False,
                "node_audit_log": [_audit("hospital_intelligence", "PASS", started, t0, msg, d.clock_fn)],
            }
        except (StaleHospitalReportError, InvalidHospitalReportError, Phase3IntegrationError) as exc:
            msg = f"{type(exc).__name__}: {exc}"
            return {
                "pipeline_status": "DATA_STALE_ESCALATED",
                "error_stage": "hospital_intelligence",
                "errors": [_err("hospital_intelligence", type(exc).__name__, str(exc))],
                "warnings": [f"DATA_STALE_OR_INVALID:{msg}"],
                "node_audit_log": [_audit("hospital_intelligence", "FAILED", started, t0, msg, d.clock_fn)],
            }
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            return {
                "pipeline_status": "DATA_STALE_ESCALATED",
                "error_stage": "hospital_intelligence",
                "errors": [_err("hospital_intelligence", type(exc).__name__, str(exc))],
                "warnings": [f"PHASE3_FAILURE:{msg}"],
                "node_audit_log": [_audit("hospital_intelligence", "FAILED", started, t0, msg, d.clock_fn)],
            }

    # 3. Intelligent Dispatch Node (Phase 4 -> Phase 5 OptimizationRequest + optional advisory ranking)
    def intelligent_dispatch_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        try:
            valid_reqs = [PatientDispatchRequest.model_validate(r) for r in state.get("validated_requests", [])]
            p3_raw = state.get("hospital_intelligence_report")
            if not p3_raw:
                raise InvalidHospitalReportError("Missing hospital_intelligence_report in workflow state.")
            p3_report = HospitalIntelligenceReport.model_validate(p3_raw)
            as_of_dt = _parse_utc_iso(state.get("as_of_timestamp_utc"))
            max_report_age = int(state.get("max_report_age_minutes", DEFAULT_MAX_REPORT_AGE_MINUTES))
            max_res_age = int(state.get("max_resource_staleness_minutes", DEFAULT_MAX_RESOURCE_STALENESS_MINUTES))
            obj = OptimizationObjective(
                state.get("optimization_objective", OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST.value)
            )
            max_time = float(state.get("max_optimization_time_seconds", 10.0))

            opt_req = build_optimization_request_from_phase4(
                optimization_id=state["optimization_id"],
                requests=valid_reqs,
                hospital_snapshot_or_report=p3_report,
                request_timestamp_utc=as_of_dt,
                optimization_objective=obj,
                max_optimization_time_seconds=max_time,
                max_report_age_minutes=max_report_age,
                max_resource_staleness_minutes=max_res_age,
            )

            advisory_summaries: List[Dict[str, Any]] = []
            extra_warnings: List[str] = []
            if state.get("include_phase4_ranking_context", True):
                for pat_req in sorted(valid_reqs, key=lambda r: r.emergency_id):
                    try:
                        snap = consume_phase3_report(
                            report_source=p3_report,
                            request=pat_req,
                            max_report_age_minutes=max_report_age,
                            max_resource_staleness_minutes=max_res_age,
                            require_constraints_match=False,
                        )
                        compat = evaluate_medical_compatibility(pat_req, snap)
                        dist = calculate_hospital_distances(pat_req, compat, snap)
                        ranking = rank_compatible_hospitals(pat_req, compat, dist, snap)
                        candidates = [
                            {
                                "hospital_id": entry.hospital_id,
                                "rank": entry.rank,
                                "total_score": entry.total_score,
                                "distance_km": entry.distance_km,
                                "compatibility_status": entry.compatibility_status,
                                "warnings": list(entry.warnings),
                            }
                            for entry in ranking.ranked_hospitals[:5]
                        ]
                        adv = Phase4AdvisoryRankingSummary(
                            emergency_id=pat_req.emergency_id,
                            patient_id=pat_req.patient_id,
                            top_ranked_hospital_id=candidates[0]["hospital_id"] if candidates else None,
                            ranked_candidates=candidates,
                            warnings=list(ranking.warnings),
                        )
                        advisory_summaries.append(adv.model_dump(mode="json"))
                    except Exception as rank_exc:
                        # Advisory ranking is OPTIONAL and read-only; never block CP-SAT!
                        extra_warnings.append(
                            f"ADVISORY_RANKING_SKIPPED:{pat_req.emergency_id}:{type(rank_exc).__name__}: {rank_exc}"
                        )

            msg = (
                f"Built OptimizationRequest for {len(opt_req.patients)} patient(s) across "
                f"{len(opt_req.hospitals)} hospital(s); advisory_rankings={len(advisory_summaries)}."
            )
            return {
                "optimization_request": opt_req.model_dump(mode="json"),
                "per_patient_dispatch_summaries": advisory_summaries,
                "error_stage": None,
                "warnings": extra_warnings,
                "node_audit_log": [_audit("intelligent_dispatch", "PASS", started, t0, msg, d.clock_fn)],
            }
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            return {
                "pipeline_status": "COMPONENT_FAILURE_ESCALATED",
                "error_stage": "intelligent_dispatch",
                "errors": [_err("intelligent_dispatch", type(exc).__name__, str(exc))],
                "warnings": [f"BATCH_BUILD_FAILURE:{msg}"],
                "node_audit_log": [_audit("intelligent_dispatch", "FAILED", started, t0, msg, d.clock_fn)],
            }

    # 4. Resource Optimization Node (constraints + injectable solver)
    def resource_optimization_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        try:
            opt_req_raw = state.get("optimization_request")
            if not opt_req_raw:
                raise ValueError("Missing optimization_request in workflow state.")
            opt_req = OptimizationRequest.model_validate(opt_req_raw)
            c_report = build_resource_constraints(opt_req)

            if not c_report.is_feasible_input:
                has_stale = any(
                    "STALE_RESOURCE_DATA" in e or "FUTURE_RESOURCE_TIMESTAMP" in e
                    for e in c_report.validation_errors
                )
                p_status: OrchestratedPipelineStatus = (
                    "DATA_STALE_ESCALATED" if has_stale else "COMPONENT_FAILURE_ESCALATED"
                )
                msg = f"Constraint validation failed: {c_report.validation_errors[:3]}"
                return {
                    "constraint_report": c_report.model_dump(mode="json"),
                    "pipeline_status": p_status,
                    "error_stage": "resource_optimization",
                    "errors": [_err("resource_optimization", "CONSTRAINT_VALIDATION_FAILED", msg)],
                    "warnings": [*c_report.warnings, *c_report.validation_errors],
                    "node_audit_log": [_audit("resource_optimization", "FAILED", started, t0, msg, d.clock_fn)],
                }

            opt_result = d.get_solver_fn()(opt_req, c_report)
            if not isinstance(opt_result, OptimizationResult):
                raise TypeError(
                    f"solver_fn must return OptimizationResult, got {type(opt_result).__name__}."
                )

            if opt_result.optimization_status == OptimizationStatus.STALE_DATA_REJECTED:
                status_out: OrchestratedPipelineStatus = "DATA_STALE_ESCALATED"
                node_st = "FAILED"
            elif opt_result.optimization_status == OptimizationStatus.SOLVER_TIMEOUT:
                status_out = "SOLVER_TIMEOUT_ESCALATED"
                node_st = "FAILED"
            elif opt_result.optimization_status in (
                OptimizationStatus.SOLVER_ERROR,
                OptimizationStatus.INVALID_REQUEST,
                OptimizationStatus.INFEASIBLE,
            ):
                status_out = "COMPONENT_FAILURE_ESCALATED"
                node_st = "FAILED"
            elif opt_result.optimization_status == OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS or (
                len(opt_result.patient_assignments) == 0
            ):
                status_out = "NO_SUITABLE_ASSIGNMENTS"
                node_st = "PASS"
            else:
                rejected = state.get("rejected_requests", [])
                if opt_result.unassigned_patients or rejected:
                    status_out = "PARTIAL_RECOMMENDED_WITH_ESCALATION"
                else:
                    status_out = "RECOMMENDED"
                node_st = "PASS"

            msg = (
                f"solver_status={opt_result.solver_status.value}, "
                f"optimization_status={opt_result.optimization_status.value}, "
                f"assigned={len(opt_result.patient_assignments)}, "
                f"unassigned={len(opt_result.unassigned_patients)}."
            )
            return {
                "constraint_report": c_report.model_dump(mode="json"),
                "optimization_result": opt_result.model_dump(mode="json"),
                "pipeline_status": status_out,
                "error_stage": None if node_st == "PASS" else "resource_optimization",
                "warnings": [*c_report.warnings, *opt_result.warnings],
                "node_audit_log": [_audit("resource_optimization", node_st, started, t0, msg, d.clock_fn)],
            }
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            return {
                "pipeline_status": "COMPONENT_FAILURE_ESCALATED",
                "error_stage": "resource_optimization",
                "errors": [_err("resource_optimization", type(exc).__name__, str(exc))],
                "warnings": [f"SOLVER_FAILURE:{msg}"],
                "node_audit_log": [_audit("resource_optimization", "FAILED", started, t0, msg, d.clock_fn)],
            }

    # 5. Resource Conflict Analysis Node
    def resource_conflict_analysis_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        try:
            opt_req = OptimizationRequest.model_validate(state["optimization_request"])
            c_rep = ResourceConstraintReport.model_validate(state["constraint_report"])
            opt_res = OptimizationResult.model_validate(state["optimization_result"])
            conflict = analyze_resource_conflicts(opt_req, c_rep, opt_res)
            msg = (
                f"contested={len(conflict.contested_resources)}, "
                f"restricted_assignments={len(conflict.restricted_hospital_assignments)}."
            )
            return {
                "conflict_report": conflict.model_dump(mode="json"),
                "warnings": list(conflict.warnings),
                "node_audit_log": [_audit("resource_conflict_analysis", "PASS", started, t0, msg, d.clock_fn)],
            }
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            return {
                "pipeline_status": "COMPONENT_FAILURE_ESCALATED",
                "error_stage": "resource_conflict_analysis",
                "errors": [_err("resource_conflict_analysis", type(exc).__name__, str(exc))],
                "warnings": [f"CONFLICT_ANALYSIS_FAILURE:{msg}"],
                "node_audit_log": [_audit("resource_conflict_analysis", "FAILED", started, t0, msg, d.clock_fn)],
            }

    # 6. Escalation Node
    def escalation_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()
        opt_req_raw = state.get("optimization_request")
        c_rep_raw = state.get("constraint_report")
        opt_res_raw = state.get("optimization_result")
        conflict_raw = state.get("conflict_report")

        if opt_req_raw and c_rep_raw and opt_res_raw and conflict_raw:
            try:
                esc = build_escalation_report(
                    request=OptimizationRequest.model_validate(opt_req_raw),
                    constraint_report=ResourceConstraintReport.model_validate(c_rep_raw),
                    result=OptimizationResult.model_validate(opt_res_raw),
                    conflict_report=ResourceConflictReport.model_validate(conflict_raw),
                    generated_at_utc=started,
                )
                msg = (
                    f"escalation_required={esc.escalation_required}, "
                    f"total_unassigned={esc.total_unassigned}."
                )
                return {
                    "escalation_report": esc.model_dump(mode="json"),
                    "paused_at_utc": state.get("paused_at_utc") or started.isoformat(),
                    "warnings": list(esc.warnings),
                    "node_audit_log": [_audit("escalation", "PASS", started, t0, msg, d.clock_fn)],
                }
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                return {
                    "pipeline_status": "COMPONENT_FAILURE_ESCALATED",
                    "error_stage": "escalation",
                    "paused_at_utc": state.get("paused_at_utc") or started.isoformat(),
                    "errors": [_err("escalation", type(exc).__name__, str(exc))],
                    "warnings": [f"ESCALATION_FAILURE:{msg}"],
                    "node_audit_log": [_audit("escalation", "FAILED", started, t0, msg, d.clock_fn)],
                }

        # Upstream stage failed before optimization/conflict reports completed — escalate cleanly.
        p_status = state.get("pipeline_status", "COMPONENT_FAILURE_ESCALATED")
        msg = (
            f"Upstream stage '{state.get('error_stage')}' halted pipeline with status "
            f"'{p_status}'; human review/escalation required with preserved audit state."
        )
        return {
            "escalation_report": None,
            "paused_at_utc": state.get("paused_at_utc") or started.isoformat(),
            "warnings": [f"UPSTREAM_ESCALATION:{p_status}"],
            "node_audit_log": [_audit("escalation", "PASS", started, t0, msg, d.clock_fn)],
        }

    # 7. Human Approval Node (LangGraph interrupt/resume + resume freshness guard)
    def human_approval_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()

        opt_res_raw = state.get("optimization_result")
        opt_res = OptimizationResult.model_validate(opt_res_raw) if opt_res_raw else None
        conflict_raw = state.get("conflict_report")
        esc_raw = state.get("escalation_report")

        proposed_assignments = list(opt_res.patient_assignments) if opt_res is not None else []
        unassigned_patients = list(opt_res.unassigned_patients) if opt_res is not None else []
        assignable_eids = [a.emergency_id for a in proposed_assignments]
        restricted_hids = sorted(
            {a.assigned_hospital_id for a in proposed_assignments if a.operating_status == "Temporarily Limited"}
        )

        as_of_dt = _parse_utc_iso(state.get("as_of_timestamp_utc"))
        max_pause_min = int(state.get("max_approval_pause_minutes", DEFAULT_MAX_APPROVAL_PAUSE_MINUTES))
        persisted_paused_at = _parse_utc_iso(state.get("paused_at_utc"))
        if persisted_paused_at is None:
            hap_raw = state.get("human_approval_payload")
            if isinstance(hap_raw, Mapping) and hap_raw.get("paused_at_utc"):
                try:
                    persisted_paused_at = _parse_utc_iso(str(hap_raw.get("paused_at_utc")))
                except Exception:
                    persisted_paused_at = None
        if persisted_paused_at is None:
            for entry in reversed(state.get("node_audit_log") or []):
                if isinstance(entry, Mapping) and entry.get("node_name") == "escalation" and entry.get("completed_at_utc"):
                    try:
                        persisted_paused_at = _parse_utc_iso(str(entry.get("completed_at_utc")))
                        break
                    except Exception:
                        pass
        paused_at = persisted_paused_at or started

        advisory_list = [
            Phase4AdvisoryRankingSummary.model_validate(x)
            for x in state.get("per_patient_dispatch_summaries", [])
        ]

        payload = HumanApprovalPayload(
            workflow_id=state["workflow_id"],
            optimization_id=state["optimization_id"],
            pipeline_status=state.get("pipeline_status", "AWAITING_HUMAN_APPROVAL"),
            as_of_timestamp_utc=as_of_dt,
            paused_at_utc=paused_at,
            max_approval_pause_minutes=max_pause_min,
            assignable_emergency_ids=assignable_eids,
            proposed_assignments=proposed_assignments,
            unassigned_patients=unassigned_patients,
            restricted_hospital_ids=restricted_hids,
            conflict_summary=(
                conflict_raw.get("escalation_summary") if isinstance(conflict_raw, Mapping) else None
            ),
            escalation_summary=(
                {
                    "total_unassigned": esc_raw.get("total_unassigned"),
                    "p1_immediate_count": (esc_raw.get("priority_counts") or {}).get("P1_IMMEDIATE", 0),
                    "priority_counts": esc_raw.get("priority_counts"),
                    "escalation_required": esc_raw.get("escalation_required"),
                }
                if isinstance(esc_raw, Mapping)
                else None
            ),
            advisory_phase4_rankings=advisory_list,
            warnings=list(dict.fromkeys(state.get("warnings", []))),
        )

        # Pause workflow cleanly via LangGraph interrupt() (or injected test hook).
        raw_response = d.get_interrupt_fn()(payload.model_dump(mode="json"))

        # Resumed with human decision payload -> validate strictly!
        resumed_at = d.clock_fn().astimezone(timezone.utc)
        decision = HumanApprovalDecision.model_validate(raw_response)

        # LangGraph replays the interrupt node on resume. For legacy checkpoints created
        # before escalation persisted paused_at_utc, remote DB load latency (e.g. Supabase
        # pg8000) can exceed 5s, so never let replay start time falsely precede decision time.
        if (
            persisted_paused_at is None
            and paused_at > decision.decided_at_utc
            and (paused_at - decision.decided_at_utc).total_seconds() <= 60.0
        ):
            paused_at = decision.decided_at_utc

        # Only exempt historical synthetic snapshot age from wall-clock comparison
        # when explicitly configured with max_report_age_minutes == 0.
        # Live hospital data and pause-window checks remain 100% strictly enforced.
        is_historical_synthetic = (
            bool(state.get("is_synthetic_data", True))
            and not bool(state.get("is_live_hospital_data", False))
            and int(state.get("max_report_age_minutes", DEFAULT_MAX_REPORT_AGE_MINUTES)) == 0
        )
        enforce_data_age = not is_historical_synthetic

        freshness_check = check_approval_resume_freshness(
            as_of_timestamp_utc=as_of_dt,
            paused_at_utc=paused_at,
            resumed_at_utc=resumed_at,
            max_approval_pause_minutes=max_pause_min,
            enforce_data_age=enforce_data_age,
        )

        # Also enforce decision.decided_at_utc against pause window!
        decision_freshness = check_approval_resume_freshness(
            as_of_timestamp_utc=as_of_dt,
            paused_at_utc=paused_at,
            resumed_at_utc=decision.decided_at_utc,
            max_approval_pause_minutes=max_pause_min,
            enforce_data_age=enforce_data_age,
        )
        effective_freshness = (
            decision_freshness if not decision_freshness.is_fresh else freshness_check
        )

        try:
            validate_human_decision_against_assignments(
                decision=decision,
                assignable_emergency_ids=assignable_eids,
                freshness_check=effective_freshness,
                paused_at_utc=paused_at,
            )
        except StaleApprovalDataError as exc:
            reassess_count = int(state.get("reassessment_count", 0)) + 1
            msg = f"Approval blocked due to stale availability; reassessment #{reassess_count} required: {exc}"
            return {
                "human_approval_payload": payload.model_dump(mode="json"),
                "paused_at_utc": paused_at.isoformat(),
                "human_decision": None,
                "approval_freshness_check": effective_freshness.model_dump(mode="json"),
                "reassessment_required": True,
                "reassessment_count": reassess_count,
                "pipeline_status": "REASSESSMENT_REQUIRED",
                "warnings": [f"STALE_APPROVAL_BLOCKED:{effective_freshness.reason_code}"],
                "node_audit_log": [
                    _audit("human_approval", "REASSESSMENT_REQUIRED", started, t0, msg, d.clock_fn)
                ],
            }

        # Map valid human decision to final orchestrated status.
        if decision.decision == HumanApprovalDecisionType.APPROVED:
            final_status: OrchestratedPipelineStatus = "APPROVED_FOR_MANUAL_DISPATCH"
        elif decision.decision == HumanApprovalDecisionType.PARTIALLY_APPROVED:
            final_status = "PARTIALLY_APPROVED_FOR_MANUAL_DISPATCH"
        elif decision.decision == HumanApprovalDecisionType.ESCALATED_EXTERNAL:
            final_status = "ESCALATED_EXTERNAL"
        else:
            final_status = "REJECTED_BY_HUMAN_REVIEWER"

        # If reviewer escalated externally and unassigned escalation records exist, record audit event.
        updated_esc_raw = esc_raw
        if (
            decision.decision == HumanApprovalDecisionType.ESCALATED_EXTERNAL
            and isinstance(esc_raw, Mapping)
        ):
            try:
                esc_obj = EscalationReport.model_validate(esc_raw)
                for rec in esc_obj.escalation_records:
                    if rec.status == EscalationStatus.PENDING_HUMAN_REVIEW:
                        esc_obj = record_human_escalation_action(
                            report=esc_obj,
                            emergency_id=rec.emergency_id,
                            new_status=EscalationStatus.ESCALATED_EXTERNAL,
                            reviewer_id=decision.reviewer_id,
                            reviewer_note=decision.reviewer_note,
                            action_timestamp_utc=decision.decided_at_utc,
                        )
                updated_esc_raw = esc_obj.model_dump(mode="json")
            except Exception:
                # Preserve original escalation report if transition already applied or invalid.
                updated_esc_raw = esc_raw

        msg = (
            f"Human reviewer '{decision.reviewer_id}' submitted decision='{decision.decision.value}' "
            f"for {len(decision.approved_emergency_ids)} emergency(ies)."
        )
        return {
            "human_approval_payload": payload.model_dump(mode="json"),
            "paused_at_utc": paused_at.isoformat(),
            "human_decision": decision.model_dump(mode="json"),
            "approval_freshness_check": effective_freshness.model_dump(mode="json"),
            "reassessment_required": False,
            "escalation_report": updated_esc_raw,
            "pipeline_status": final_status,
            "node_audit_log": [_audit("human_approval", "PASS", started, t0, msg, d.clock_fn)],
        }

    # 8. Final Recommendation Node
    def final_recommendation_node(state: MediFlowWorkflowState) -> Dict[str, Any]:
        started = d.clock_fn().astimezone(timezone.utc)
        t0 = time.monotonic()

        raw_reqs = state.get("raw_requests", [])
        valid_reqs = state.get("validated_requests", [])
        rejected_reqs = [RejectedBatchRequest.model_validate(r) for r in state.get("rejected_requests", [])]

        opt_req = (
            OptimizationRequest.model_validate(state["optimization_request"])
            if state.get("optimization_request")
            else None
        )
        c_rep = (
            ResourceConstraintReport.model_validate(state["constraint_report"])
            if state.get("constraint_report")
            else None
        )
        opt_res = (
            OptimizationResult.model_validate(state["optimization_result"])
            if state.get("optimization_result")
            else None
        )
        conflict_rep = (
            ResourceConflictReport.model_validate(state["conflict_report"])
            if state.get("conflict_report")
            else None
        )
        esc_rep = (
            EscalationReport.model_validate(state["escalation_report"])
            if state.get("escalation_report")
            else None
        )
        human_decision = (
            HumanApprovalDecision.model_validate(state["human_decision"])
            if state.get("human_decision")
            else None
        )
        freshness_check_raw = state.get("approval_freshness_check")
        approved_eids = list(human_decision.approved_emergency_ids) if human_decision else []

        assignments = list(opt_res.patient_assignments) if opt_res else []
        unassigned = list(opt_res.unassigned_patients) if opt_res else []
        p_status = state.get("pipeline_status", "COMPONENT_FAILURE_ESCALATED")

        audit_entries = [
            NodeAuditEntry.model_validate(e) for e in state.get("node_audit_log", [])
        ]
        final_audit = _audit(
            "final_recommendation",
            "PASS",
            started,
            t0,
            f"Finalized report status='{p_status}', approved={len(approved_eids)}.",
            d.clock_fn,
        )
        audit_entries.append(NodeAuditEntry.model_validate(final_audit))

        report = OrchestratedDispatchReport(
            workflow_id=state["workflow_id"],
            optimization_id=state["optimization_id"],
            pipeline_status=p_status,
            source_pipeline_status=None,
            generated_at_utc=started,
            as_of_timestamp_utc=_parse_utc_iso(state.get("as_of_timestamp_utc")),
            total_submitted_requests=len(raw_reqs),
            valid_request_count=len(valid_reqs),
            rejected_request_count=len(rejected_reqs),
            assigned_count=len(assignments),
            approved_count=len(approved_eids),
            unassigned_count=len(unassigned),
            escalation_required=(
                bool(unassigned)
                or bool(rejected_reqs)
                or bool(state.get("reassessment_required", False))
                or p_status
                not in ("APPROVED_FOR_MANUAL_DISPATCH", "RECOMMENDED")
            ),
            reassessment_required=bool(state.get("reassessment_required", False)),
            reassessment_count=int(state.get("reassessment_count", 0)),
            rejected_requests=rejected_reqs,
            final_assignments=assignments,
            approved_emergency_ids=approved_eids,
            unassigned_patients=unassigned,
            optimization_request=opt_req,
            constraint_report=c_rep,
            optimization_result=opt_res,
            conflict_report=conflict_rep,
            escalation_report=esc_rep,
            per_patient_dispatch_summaries=[
                Phase4AdvisoryRankingSummary.model_validate(x)
                for x in state.get("per_patient_dispatch_summaries", [])
            ],
            provenance=state.get("provenance"),
            freshness=state.get("freshness"),
            approval_freshness_check=freshness_check_raw,
            human_decision=human_decision,
            node_audit_log=audit_entries,
            errors=list(state.get("errors", [])),
            warnings=list(dict.fromkeys(state.get("warnings", []))),
        )
        return {
            "final_recommendation": report.model_dump(mode="json"),
            "generated_at_utc": started.isoformat(),
            "node_audit_log": [final_audit],
        }

    return {
        "emergency_intelligence": emergency_intelligence_node,
        "hospital_intelligence": hospital_intelligence_node,
        "intelligent_dispatch": intelligent_dispatch_node,
        "resource_optimization": resource_optimization_node,
        "resource_conflict_analysis": resource_conflict_analysis_node,
        "escalation": escalation_node,
        "human_approval": human_approval_node,
        "final_recommendation": final_recommendation_node,
    }


__all__ = [
    "ClockFn",
    "InterruptFn",
    "OrchestratorDependencies",
    "SolverFn",
    "make_nodes",
]
