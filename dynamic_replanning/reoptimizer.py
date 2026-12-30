"""Phase 7 Steps 7.3, 7.4 & 7.5: Safe Reoptimization & Change Analysis Engine.

Reuses Phase 4/5 public APIs directly (never rebuilds the CP-SAT solver):
- ``batch_builder.build_optimization_request_from_phase4``
- ``resource_constraints.build_resource_constraints``
- injectable ``solver_fn`` (lazy OR-Tools default)
- ``conflict_handler.analyze_resource_conflicts``
- ``escalation.build_escalation_report``

Safety invariants:
- Replanning output is NEVER an automatic authorization to move patients,
  reserve beds, dispatch ambulances, or cancel hospital acceptances.
- Previous recommendation artifacts are preserved verbatim alongside the new result.
- Duplicate events and already-processed idempotency keys are ignored safely.
- Human approval is mandatory on every revised recommendation.
- No LLM can override solver results.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    StaleHospitalReportError,
    validate_report_freshness,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import (
    ResourceConflictReport,
    analyze_resource_conflicts,
)
from resource_optimization_engine.escalation import EscalationReport, build_escalation_report
from resource_optimization_engine.resource_constraints import (
    ResourceConstraintReport,
    build_resource_constraints,
)
from resource_optimization_engine.schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationResult,
)

from .change_detector import EventDeduplicator, compute_batch_idempotency_key
from .reassessment import assess_replanning_need
from .schemas import (
    AssignmentChange,
    AssignmentChangeType,
    EscalationPriorityChange,
    HospitalSnapshotDiff,
    RecommendationChangeReport,
    ReplanningEvent,
    ReplanningResult,
    ReplanningVersionInfo,
)

SolverFn = Callable[[OptimizationRequest, ResourceConstraintReport], OptimizationResult]


def _default_solver_fn(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
) -> OptimizationResult:
    from resource_optimization_engine.solver import solve_optimization

    return solve_optimization(request, constraint_report=constraint_report)


def compare_recommendations(
    previous_result: Optional[OptimizationResult],
    updated_result: OptimizationResult,
    previous_conflict: Optional[ResourceConflictReport],
    updated_conflict: ResourceConflictReport,
    previous_escalation: Optional[EscalationReport],
    updated_escalation: EscalationReport,
    diff: HospitalSnapshotDiff,
) -> RecommendationChangeReport:
    """Step 7.4: Deterministic diff explaining every changed assignment & bottleneck."""
    prev_asn = {a.emergency_id: a for a in (previous_result.patient_assignments if previous_result else [])}
    upd_asn = {a.emergency_id: a for a in updated_result.patient_assignments}
    prev_un = {u.emergency_id: u for u in (previous_result.unassigned_patients if previous_result else [])}
    upd_un = {u.emergency_id: u for u in updated_result.unassigned_patients}

    unchanged: List[AssignmentChange] = []
    changed: List[AssignmentChange] = []
    newly_assigned: List[AssignmentChange] = []
    newly_unassigned: List[AssignmentChange] = []

    all_eids = sorted(set(prev_asn) | set(upd_asn) | set(prev_un) | set(upd_un))
    for eid in all_eids:
        pa = prev_asn.get(eid)
        ua = upd_asn.get(eid)
        if pa is not None and ua is not None:
            if pa.assigned_hospital_id == ua.assigned_hospital_id:
                unchanged.append(
                    AssignmentChange(
                        emergency_id=eid,
                        patient_id=ua.patient_id,
                        change_type=AssignmentChangeType.UNCHANGED,
                        previous_hospital_id=pa.assigned_hospital_id,
                        updated_hospital_id=ua.assigned_hospital_id,
                        previous_travel_cost=pa.travel_cost,
                        updated_travel_cost=ua.travel_cost,
                        explanation=f"Remained assigned to {ua.assigned_hospital_id} (pending human approval).",
                    )
                )
            else:
                reason_hint = (
                    f"{pa.assigned_hospital_id} became unavailable"
                    if pa.assigned_hospital_id in diff.newly_unavailable_hospitals
                    else "updated capacities/costs shifted the optimal CP-SAT assignment"
                )
                changed.append(
                    AssignmentChange(
                        emergency_id=eid,
                        patient_id=ua.patient_id,
                        change_type=AssignmentChangeType.CHANGED_HOSPITAL,
                        previous_hospital_id=pa.assigned_hospital_id,
                        updated_hospital_id=ua.assigned_hospital_id,
                        previous_travel_cost=pa.travel_cost,
                        updated_travel_cost=ua.travel_cost,
                        explanation=(
                            f"Shifted from {pa.assigned_hospital_id} to {ua.assigned_hospital_id} "
                            f"because {reason_hint}. Human confirmation required before acting."
                        ),
                    )
                )
        elif pa is None and ua is not None:
            newly_assigned.append(
                AssignmentChange(
                    emergency_id=eid,
                    patient_id=ua.patient_id,
                    change_type=AssignmentChangeType.NEWLY_ASSIGNED,
                    previous_hospital_id=None,
                    updated_hospital_id=ua.assigned_hospital_id,
                    previous_travel_cost=None,
                    updated_travel_cost=ua.travel_cost,
                    explanation=(
                        f"Newly assigned to {ua.assigned_hospital_id} following updated hospital "
                        "capacity or new emergency registration. Human confirmation required."
                    ),
                )
            )
        elif pa is not None and ua is None:
            newly_unassigned.append(
                AssignmentChange(
                    emergency_id=eid,
                    patient_id=pa.patient_id,
                    change_type=AssignmentChangeType.NEWLY_UNASSIGNED,
                    previous_hospital_id=pa.assigned_hospital_id,
                    updated_hospital_id=None,
                    previous_travel_cost=pa.travel_cost,
                    updated_travel_cost=None,
                    explanation=(
                        f"Previously assigned to {pa.assigned_hospital_id}, now unassigned due to "
                        "updated capacity/status constraints. Escalate for human review."
                    ),
                )
            )

    def _bottleneck_keys(rep: Optional[ResourceConflictReport]) -> Set[str]:
        if rep is None:
            return set()
        return {
            f"{hid}:{res}"
            for hid, res_list in rep.exhausted_resources_by_hospital.items()
            for res in res_list
        }

    prev_bn = _bottleneck_keys(previous_conflict)
    upd_bn = _bottleneck_keys(updated_conflict)

    prev_prio = {
        r.emergency_id: r.priority.value
        for r in (previous_escalation.escalation_records if previous_escalation else [])
    }
    upd_prio = {r.emergency_id: r.priority.value for r in updated_escalation.escalation_records}
    prio_changes = [
        EscalationPriorityChange(
            emergency_id=eid,
            previous_priority=prev_prio.get(eid),
            updated_priority=upd_prio.get(eid),
        )
        for eid in sorted(set(prev_prio) | set(upd_prio))
        if prev_prio.get(eid) != upd_prio.get(eid)
    ]

    summary = (
        f"unchanged={len(unchanged)}, changed_hospital={len(changed)}, "
        f"newly_assigned={len(newly_assigned)}, newly_unassigned={len(newly_unassigned)}, "
        f"added_bottlenecks={len(upd_bn - prev_bn)}, resolved_bottlenecks={len(prev_bn - upd_bn)}. "
        "Revised recommendations require explicit human approval."
    )
    return RecommendationChangeReport(
        unchanged_assignments=unchanged,
        changed_assignments=changed,
        newly_assigned_emergencies=newly_assigned,
        newly_unassigned_emergencies=newly_unassigned,
        previous_bottlenecks=sorted(prev_bn),
        updated_bottlenecks=sorted(upd_bn),
        added_bottlenecks=sorted(upd_bn - prev_bn),
        resolved_bottlenecks=sorted(prev_bn - upd_bn),
        changed_escalation_priorities=prio_changes,
        human_readable_summary=summary,
    )


def run_dynamic_replanning(
    previous_report: HospitalIntelligenceReport,
    updated_report: HospitalIntelligenceReport,
    previous_requests: Sequence[PatientDispatchRequest],
    current_requests: Sequence[PatientDispatchRequest],
    previous_result: Optional[OptimizationResult],
    previous_conflict: Optional[ResourceConflictReport] = None,
    previous_escalation: Optional[EscalationReport] = None,
    previous_optimization_id: str = "OPT-V1",
    previous_workflow_id: Optional[str] = None,
    replan_version: int = 2,
    max_replanning_cycles: int = 5,
    reference_timestamp_utc: Optional[datetime] = None,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    optimization_objective: OptimizationObjective = OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
    max_optimization_time_seconds: float = 10.0,
    external_events: Optional[Sequence[ReplanningEvent]] = None,
    deduplicator: Optional[EventDeduplicator] = None,
    solver_fn: Optional[SolverFn] = None,
    generated_at_utc: Optional[datetime] = None,
    force_reoptimize: bool = False,
) -> ReplanningResult:
    """Execute Steps 7.1–7.5 safely with versioning, idempotency, and human-review lock."""
    gen_ts = (generated_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ref_ts = (reference_timestamp_utc or updated_report.as_of_timestamp_utc).astimezone(timezone.utc)
    prev_eids = [r.emergency_id for r in previous_requests]
    cur_eids = [r.emergency_id for r in current_requests]

    new_opt_id = f"{previous_optimization_id}__v{replan_version}"
    new_wf_id = f"{previous_workflow_id}__v{replan_version}" if previous_workflow_id else f"WF-{new_opt_id}"

    # Loop-bound guard (Step 7.6 safety)
    if replan_version > max_replanning_cycles + 1:
        version_info = ReplanningVersionInfo(
            replan_version=replan_version,
            previous_workflow_id=previous_workflow_id,
            new_workflow_id=new_wf_id,
            previous_optimization_id=previous_optimization_id,
            new_optimization_id=new_opt_id,
            trigger_event_ids=[e.event_id for e in (external_events or [])],
            idempotency_key=compute_batch_idempotency_key(
                external_events or [], previous_report.as_of_timestamp_utc, updated_report.as_of_timestamp_utc, cur_eids
            ),
        )
        return ReplanningResult(
            status="MAX_REPLANNING_CYCLES_EXCEEDED",
            generated_at_utc=gen_ts,
            version_info=version_info,
            previous_optimization_result=previous_result,
            warnings=[f"MAX_REPLANNING_CYCLES_EXCEEDED: replan_version={replan_version} exceeds cap {max_replanning_cycles}."],
        )

    reassessment, detected_events = assess_replanning_need(
        reassessment_id=f"REASSESS-{new_opt_id}",
        previous_report=previous_report,
        updated_report=updated_report,
        previous_result=previous_result,
        previous_emergency_ids=prev_eids,
        current_requests=current_requests,
        conflict_report=previous_conflict,
        reference_timestamp_utc=ref_ts,
        max_report_age_minutes=max_report_age_minutes,
    )
    all_events = list(detected_events) + list(external_events or [])
    idem_key = compute_batch_idempotency_key(
        all_events, previous_report.as_of_timestamp_utc, updated_report.as_of_timestamp_utc, cur_eids
    )

    dup_ids: List[str] = []
    if deduplicator is not None and all_events:
        fresh_events, dup_ids = deduplicator.filter_new(all_events)
    else:
        fresh_events = all_events

    version_info = ReplanningVersionInfo(
        replan_version=replan_version,
        previous_workflow_id=previous_workflow_id,
        new_workflow_id=new_wf_id,
        previous_optimization_id=previous_optimization_id,
        new_optimization_id=new_opt_id,
        trigger_event_ids=[e.event_id for e in fresh_events],
        idempotency_key=idem_key,
    )

    base_warnings = [
        "SYNTHETIC_DEMONSTRATION_DATA_ONLY: Replanning reflects simulated data, NOT live hospital availability.",
        "HUMAN_APPROVAL_REQUIRED: Revised recommendations do NOT automatically move patients, reserve beds, dispatch ambulances, or cancel acceptances.",
        *reassessment.warnings,
    ]

    # Duplicate event protection (idempotency)
    if deduplicator is not None and all_events and not fresh_events and not force_reoptimize:
        return ReplanningResult(
            status="DUPLICATE_EVENT_IGNORED",
            generated_at_utc=gen_ts,
            version_info=version_info,
            events_processed=[],
            duplicate_event_ids=dup_ids,
            reassessment=reassessment,
            previous_optimization_result=previous_result,
            warnings=[*base_warnings, f"DUPLICATE_EVENTS_IGNORED:{len(dup_ids)}"],
        )

    # Freshness gate (Step 7.3 + 7.5)
    try:
        validate_report_freshness(
            report=updated_report,
            reference_timestamp_utc=ref_ts,
            max_report_age_minutes=max_report_age_minutes,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
    except StaleHospitalReportError as exc:
        return ReplanningResult(
            status="STALE_DATA_REJECTED",
            generated_at_utc=gen_ts,
            version_info=version_info,
            events_processed=fresh_events,
            duplicate_event_ids=dup_ids,
            reassessment=reassessment,
            previous_optimization_result=previous_result,
            warnings=[*base_warnings, f"STALE_HOSPITAL_DATA:{exc}"],
        )

    if not reassessment.requires_reoptimization and not force_reoptimize:
        return ReplanningResult(
            status="NO_REOPTIMIZATION_NEEDED",
            generated_at_utc=gen_ts,
            version_info=version_info,
            events_processed=fresh_events,
            duplicate_event_ids=dup_ids,
            reassessment=reassessment,
            previous_optimization_result=previous_result,
            warnings=base_warnings,
        )

    # Rebuild optimization request, constraints, solve, conflict & escalation
    try:
        eff_solver = solver_fn if solver_fn is not None else _default_solver_fn
        opt_req = build_optimization_request_from_phase4(
            optimization_id=new_opt_id,
            requests=current_requests,
            hospital_snapshot_or_report=updated_report,
            request_timestamp_utc=ref_ts,
            optimization_objective=optimization_objective,
            max_optimization_time_seconds=max_optimization_time_seconds,
            max_report_age_minutes=max_report_age_minutes,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
        c_rep = build_resource_constraints(opt_req)
        if not c_rep.is_feasible_input:
            return ReplanningResult(
                status="STALE_DATA_REJECTED"
                if any("STALE_RESOURCE_DATA" in e for e in c_rep.validation_errors)
                else "COMPONENT_FAILURE_ESCALATED",
                generated_at_utc=gen_ts,
                version_info=version_info,
                events_processed=fresh_events,
                duplicate_event_ids=dup_ids,
                reassessment=reassessment,
                previous_optimization_result=previous_result,
                updated_optimization_request=opt_req,
                updated_constraint_report=c_rep,
                warnings=[*base_warnings, *c_rep.validation_errors],
            )
        upd_res = eff_solver(opt_req, c_rep)
        upd_conflict = analyze_resource_conflicts(opt_req, c_rep, upd_res)
        upd_esc = build_escalation_report(
            request=opt_req,
            constraint_report=c_rep,
            result=upd_res,
            conflict_report=upd_conflict,
            generated_at_utc=gen_ts,
        )
        change_rep = compare_recommendations(
            previous_result=previous_result,
            updated_result=upd_res,
            previous_conflict=previous_conflict,
            updated_conflict=upd_conflict,
            previous_escalation=previous_escalation,
            updated_escalation=upd_esc,
            diff=reassessment.diff,
        )
        return ReplanningResult(
            status="REOPTIMIZED_PENDING_HUMAN_APPROVAL",
            generated_at_utc=gen_ts,
            version_info=version_info,
            events_processed=fresh_events,
            duplicate_event_ids=dup_ids,
            reassessment=reassessment,
            previous_optimization_result=previous_result,
            updated_optimization_request=opt_req,
            updated_constraint_report=c_rep,
            updated_optimization_result=upd_res,
            updated_conflict_report=upd_conflict,
            updated_escalation_report=upd_esc,
            change_report=change_rep,
            warnings=list(dict.fromkeys([*base_warnings, *c_rep.warnings, *upd_res.warnings])),
        )
    except Exception as exc:
        return ReplanningResult(
            status="COMPONENT_FAILURE_ESCALATED",
            generated_at_utc=gen_ts,
            version_info=version_info,
            events_processed=fresh_events,
            duplicate_event_ids=dup_ids,
            reassessment=reassessment,
            previous_optimization_result=previous_result,
            warnings=[*base_warnings, f"REPLANNING_FAILURE:{type(exc).__name__}: {exc}"],
        )


def save_replanning_result(result: ReplanningResult, output_path: Path) -> Path:
    """Persist a validated ``ReplanningResult`` outside ``mediflow_output/``."""
    target = Path(output_path).resolve()
    if "mediflow_output" in {p.lower() for p in target.parts}:
        raise ValueError(f"Refusing to write replanning output inside mediflow_output/: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result.model_dump(mode="json"), indent=2), encoding="utf-8")
    return target


def load_replanning_result(input_path: Path) -> ReplanningResult:
    """Load and validate a ``ReplanningResult`` from JSON."""
    return ReplanningResult.model_validate_json(Path(input_path).read_text(encoding="utf-8"))
