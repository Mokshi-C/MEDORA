"""Phase 5 Step 5.7: Central End-to-End Batch Dispatch Integration Pipeline.

Thin orchestrator connecting Phases 3, 4, and 5 without duplicating any domain
logic or modifying existing modules:

    1. Validate batch requests & quarantine invalid / duplicate ``emergency_id`` entries.
    2. Fetch live Phase 3 ``HospitalIntelligenceReport`` or validate pre-generated JSON/dict.
    3. Build ``OptimizationRequest`` via ``batch_builder.build_optimization_request_from_phase4``
       (reusing Phase 4 compatibility + Haversine distance calculations read-only).
    4. Build deterministic shared resource constraints via ``resource_constraints.build_resource_constraints``.
    5. Run multi-patient solver via injectable ``solver_fn`` (lazy-loads OR-Tools CP-SAT
       ``solver.solve_optimization`` only when no custom ``solver_fn`` is injected).
    6. Analyze resource conflicts via ``conflict_handler.analyze_resource_conflicts``.
    7. Build priority-ordered human escalation report via ``escalation.build_escalation_report``.

Safety invariants:
- Fails closed when zero valid requests remain (``INVALID_BATCH``).
- Fails safely on stale/missing data (``DATA_STALE_ESCALATED``), solver timeout
  (``SOLVER_TIMEOUT_ESCALATED``), or any component exception (``COMPONENT_FAILURE_ESCALATED``),
  preserving all audit artifacts produced by completed earlier stages.
- NEVER treats forecasted occupancy as confirmed available capacity.
- NEVER assigns medically incompatible or ``Completely Unavailable`` hospitals.
- ALWAYS sets ``automatic_dispatch_performed=False``, ``requires_human_approval=True``,
  ``bed_reserved=False``, ``ambulance_dispatched=False``.
- Refuses persisting JSON outputs inside ``mediflow_output/``.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Sequence, Set, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.schemas import DataProvenance, HospitalIntelligenceReport

from intelligent_dispatch_agent.phase3_bridge import (
    DEFAULT_MAX_REPORT_AGE_MINUTES,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DataFreshnessInfo,
    InvalidHospitalReportError,
    Phase3IntegrationError,
    ReportSource,
    StaleHospitalReportError,
    load_and_validate_phase3_report,
    validate_report_freshness,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

from .batch_builder import build_optimization_request_from_phase4
from .conflict_handler import ResourceConflictReport, analyze_resource_conflicts
from .escalation import EscalationReport, build_escalation_report
from .resource_constraints import ResourceConstraintReport, build_resource_constraints
from .schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    UnassignedPatient,
)

SCHEMA_VERSION = "1.0.0"

PipelineStatus = Literal[
    "RECOMMENDED",
    "PARTIAL_RECOMMENDED_WITH_ESCALATION",
    "NO_SUITABLE_ASSIGNMENTS",
    "DATA_STALE_ESCALATED",
    "INVALID_BATCH",
    "SOLVER_TIMEOUT_ESCALATED",
    "COMPONENT_FAILURE_ESCALATED",
]

StageStatus = Literal["PASS", "SKIPPED", "FAILED"]

SolverFn = Callable[[OptimizationRequest, ResourceConstraintReport], OptimizationResult]


def _default_solver_fn(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
) -> OptimizationResult:
    """Lazy wrapper so pure-Python callers never load OR-Tools DLLs at import time."""
    from .solver import solve_optimization

    return solve_optimization(request, constraint_report=constraint_report)


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value.astimezone(timezone.utc)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StageOutcome(_StrictModel):
    """Execution status and audit detail for one pipeline stage."""

    stage_name: str
    status: StageStatus
    duration_ms: float = Field(ge=0.0)
    message: str


class RejectedBatchRequest(_StrictModel):
    """Quarantined raw emergency request rejected before optimization."""

    index: int = Field(ge=0)
    emergency_id: str
    patient_id: str
    reason_code: str
    detail: str


class BatchDispatchRecommendationReport(_StrictModel):
    """Complete end-to-end Phase 3 -> 4 -> 5 batch recommendation & audit envelope."""

    schema_version: str = SCHEMA_VERSION
    optimization_id: str
    pipeline_status: PipelineStatus
    generated_at_utc: datetime
    as_of_timestamp_utc: Optional[datetime] = None
    total_submitted_requests: int = Field(ge=0)
    valid_request_count: int = Field(ge=0)
    rejected_request_count: int = Field(ge=0)
    assigned_count: int = Field(ge=0)
    unassigned_count: int = Field(ge=0)
    escalation_required: bool
    stage_outcomes: List[StageOutcome] = Field(default_factory=list)
    rejected_requests: List[RejectedBatchRequest] = Field(default_factory=list)
    final_assignments: List[PatientAssignment] = Field(default_factory=list)
    unassigned_patients: List[UnassignedPatient] = Field(default_factory=list)
    optimization_request: Optional[OptimizationRequest] = None
    constraint_report: Optional[ResourceConstraintReport] = None
    optimization_result: Optional[OptimizationResult] = None
    conflict_report: Optional[ResourceConflictReport] = None
    escalation_report: Optional[EscalationReport] = None
    provenance: Optional[DataProvenance] = None
    freshness: Optional[DataFreshnessInfo] = None
    warnings: List[str] = Field(default_factory=list)
    automatic_dispatch_performed: Literal[False] = False
    requires_human_approval: Literal[True] = True
    bed_reserved: Literal[False] = False
    ambulance_dispatched: Literal[False] = False
    forecast_used_as_capacity: Literal[False] = False
    is_synthetic_data: Literal[True] = True
    is_live_hospital_data: Literal[False] = False

    @field_validator("generated_at_utc")
    @classmethod
    def _tz_gen(cls, value: datetime) -> datetime:
        return _ensure_utc(value, "generated_at_utc")

    @field_validator("as_of_timestamp_utc")
    @classmethod
    def _tz_as_of(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _ensure_utc(value, "as_of_timestamp_utc") if value is not None else None


_BASE_WARNINGS: List[str] = [
    "SYNTHETIC_DEMONSTRATION_DATA_ONLY: All hospital records, resources, coordinates, and forecasts are simulated — NOT live hospital availability.",
    "HUMAN_APPROVAL_REQUIRED: Recommendations are decision-support only; no beds reserved, patients allocated, or ambulances dispatched automatically.",
    "NO_FORECAST_USED_AS_CAPACITY: Predicted occupancy/demand (forecast_t_plus_3h) was never treated as confirmed capacity.",
]


def _quarantine_requests(
    raw_requests: Sequence[Union[PatientDispatchRequest, Mapping[str, Any]]],
) -> Tuple[List[PatientDispatchRequest], List[RejectedBatchRequest]]:
    """Validate each request independently and quarantine invalid/duplicate entries."""
    valid: List[PatientDispatchRequest] = []
    rejected: List[RejectedBatchRequest] = []
    seen_eids: Set[str] = set()

    for idx, item in enumerate(raw_requests):
        try:
            if isinstance(item, PatientDispatchRequest):
                req = PatientDispatchRequest.model_validate(item.model_dump(mode="python"))
            elif isinstance(item, Mapping):
                req = PatientDispatchRequest.model_validate(dict(item))
            else:
                raise TypeError(
                    f"Expected PatientDispatchRequest or Mapping, got {type(item).__name__}."
                )
        except (ValidationError, TypeError, ValueError) as exc:
            raw_eid = str(item.get("emergency_id", "UNKNOWN")) if isinstance(item, Mapping) else "UNKNOWN"
            raw_pid = str(item.get("patient_id", "UNKNOWN")) if isinstance(item, Mapping) else "UNKNOWN"
            rejected.append(
                RejectedBatchRequest(
                    index=idx,
                    emergency_id=raw_eid,
                    patient_id=raw_pid,
                    reason_code="INVALID_PATIENT_REQUEST",
                    detail=str(exc),
                )
            )
            continue

        if req.emergency_id in seen_eids:
            rejected.append(
                RejectedBatchRequest(
                    index=idx,
                    emergency_id=req.emergency_id,
                    patient_id=req.patient_id,
                    reason_code="DUPLICATE_EMERGENCY_ID",
                    detail=(
                        f"Duplicate emergency_id '{req.emergency_id}' quarantined; "
                        "only the first valid occurrence is kept in the optimization batch."
                    ),
                )
            )
            continue

        seen_eids.add(req.emergency_id)
        valid.append(req)

    return valid, rejected


class BatchDispatchPipeline:
    """Thin central orchestrator wiring Phase 3, Phase 4, and Phase 5 together."""

    def __init__(
        self,
        phase3_agent: Optional[HospitalIntelligenceAgent] = None,
        solver_fn: Optional[SolverFn] = None,
        default_max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
        default_max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    ) -> None:
        self._phase3_agent = phase3_agent
        self._solver_fn: SolverFn = solver_fn if solver_fn is not None else _default_solver_fn
        self.default_max_report_age_minutes = default_max_report_age_minutes
        self.default_max_resource_staleness_minutes = default_max_resource_staleness_minutes

    def _get_phase3_agent(self) -> HospitalIntelligenceAgent:
        if self._phase3_agent is None:
            self._phase3_agent = HospitalIntelligenceAgent()
        return self._phase3_agent

    def run(
        self,
        optimization_id: str,
        raw_requests: Sequence[Union[PatientDispatchRequest, Mapping[str, Any]]],
        report_source: Optional[ReportSource] = None,
        as_of_timestamp_utc: Optional[datetime] = None,
        optimization_objective: OptimizationObjective = OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
        max_optimization_time_seconds: float = 10.0,
        max_report_age_minutes: Optional[int] = None,
        max_resource_staleness_minutes: Optional[int] = None,
        generated_at_utc: Optional[datetime] = None,
    ) -> BatchDispatchRecommendationReport:
        """Execute all seven end-to-end MediFlow stages safely."""
        gen_ts = (
            _ensure_utc(generated_at_utc, "generated_at_utc")
            if generated_at_utc is not None
            else datetime.now(timezone.utc)
        )
        eff_report_age = (
            self.default_max_report_age_minutes
            if max_report_age_minutes is None
            else max_report_age_minutes
        )
        eff_res_age = (
            self.default_max_resource_staleness_minutes
            if max_resource_staleness_minutes is None
            else max_resource_staleness_minutes
        )

        stages: List[StageOutcome] = []
        warnings: List[str] = list(_BASE_WARNINGS)
        total_submitted = len(raw_requests) if raw_requests is not None else 0

        # Audit slots preserved even if a later stage fails.
        provenance: Optional[DataProvenance] = None
        freshness: Optional[DataFreshnessInfo] = None
        opt_request: Optional[OptimizationRequest] = None
        c_report: Optional[ResourceConstraintReport] = None
        opt_result: Optional[OptimizationResult] = None
        conflict_report: Optional[ResourceConflictReport] = None
        esc_report: Optional[EscalationReport] = None
        resolved_as_of: Optional[datetime] = (
            _ensure_utc(as_of_timestamp_utc, "as_of_timestamp_utc")
            if as_of_timestamp_utc is not None
            else None
        )

        def build_report(
            status: PipelineStatus,
            valid_count: int,
            rejected_reqs: List[RejectedBatchRequest],
            escalation_required: bool,
        ) -> BatchDispatchRecommendationReport:
            assignments = list(opt_result.patient_assignments) if opt_result is not None else []
            unassigned = list(opt_result.unassigned_patients) if opt_result is not None else []
            return BatchDispatchRecommendationReport(
                optimization_id=optimization_id,
                pipeline_status=status,
                generated_at_utc=gen_ts,
                as_of_timestamp_utc=resolved_as_of,
                total_submitted_requests=total_submitted,
                valid_request_count=valid_count,
                rejected_request_count=len(rejected_reqs),
                assigned_count=len(assignments),
                unassigned_count=len(unassigned),
                escalation_required=escalation_required,
                stage_outcomes=stages,
                rejected_requests=rejected_reqs,
                final_assignments=assignments,
                unassigned_patients=unassigned,
                optimization_request=opt_request,
                constraint_report=c_report,
                optimization_result=opt_result,
                conflict_report=conflict_report,
                escalation_report=esc_report,
                provenance=provenance,
                freshness=freshness,
                warnings=list(dict.fromkeys(warnings)),
            )

        # --- Stage 1: Emergency Registration, Validation & Quarantine ---
        t0 = time.monotonic()
        if not raw_requests:
            stages.append(
                StageOutcome(
                    stage_name="1_request_validation_and_quarantine",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message="Empty batch: no emergency requests supplied.",
                )
            )
            warnings.append("INVALID_BATCH: Zero emergency requests supplied.")
            return build_report("INVALID_BATCH", 0, [], True)

        valid_requests, rejected_requests = _quarantine_requests(raw_requests)
        if rejected_requests:
            warnings.append(
                f"QUARANTINED_REQUESTS:{len(rejected_requests)} invalid/duplicate request(s) quarantined before optimization."
            )
        if not valid_requests:
            stages.append(
                StageOutcome(
                    stage_name="1_request_validation_and_quarantine",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"All {total_submitted} request(s) failed validation or were duplicates.",
                )
            )
            warnings.append("INVALID_BATCH: Zero valid emergency requests remained after quarantine.")
            return build_report("INVALID_BATCH", 0, rejected_requests, True)

        stages.append(
            StageOutcome(
                stage_name="1_request_validation_and_quarantine",
                status="PASS",
                duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                message=f"Validated {len(valid_requests)} request(s); quarantined {len(rejected_requests)}.",
            )
        )

        # Resolve reference timestamp from explicit arg or latest validated request.
        if resolved_as_of is None:
            resolved_as_of = max(r.request_timestamp_utc for r in valid_requests)

        # --- Stage 2: Hospital Intelligence & Freshness Validation ---
        t0 = time.monotonic()
        validated_p3_report: Optional[HospitalIntelligenceReport] = None
        try:
            if report_source is not None:
                validated_p3_report = load_and_validate_phase3_report(report_source)
                freshness = validate_report_freshness(
                    report=validated_p3_report,
                    reference_timestamp_utc=resolved_as_of,
                    max_report_age_minutes=eff_report_age,
                    max_resource_staleness_minutes=eff_res_age,
                )
            else:
                validated_p3_report = self._get_phase3_agent().generate_snapshot(
                    as_of_timestamp_utc=resolved_as_of,
                    constraints=None,
                    max_resource_staleness_minutes=eff_res_age,
                )
                freshness = validate_report_freshness(
                    report=validated_p3_report,
                    reference_timestamp_utc=resolved_as_of,
                    max_report_age_minutes=eff_report_age,
                    max_resource_staleness_minutes=eff_res_age,
                )
            provenance = validated_p3_report.data_provenance
            stages.append(
                StageOutcome(
                    stage_name="2_hospital_intelligence_and_freshness",
                    status="PASS",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"Validated {len(validated_p3_report.hospitals)} hospitals as of "
                        f"{validated_p3_report.as_of_timestamp_utc.isoformat()}."
                    ),
                )
            )
        except (StaleHospitalReportError, InvalidHospitalReportError, Phase3IntegrationError) as exc:
            stages.append(
                StageOutcome(
                    stage_name="2_hospital_intelligence_and_freshness",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"DATA_STALE_OR_INVALID:{type(exc).__name__}: {exc}")
            return build_report("DATA_STALE_ESCALATED", len(valid_requests), rejected_requests, True)
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="2_hospital_intelligence_and_freshness",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"PHASE3_FAILURE:{type(exc).__name__}: {exc}")
            return build_report("DATA_STALE_ESCALATED", len(valid_requests), rejected_requests, True)

        # --- Stage 3: Phase 4 Compatibility + Distance -> OptimizationRequest ---
        t0 = time.monotonic()
        try:
            opt_request = build_optimization_request_from_phase4(
                optimization_id=optimization_id,
                requests=valid_requests,
                hospital_snapshot_or_report=validated_p3_report,
                request_timestamp_utc=resolved_as_of,
                optimization_objective=optimization_objective,
                max_optimization_time_seconds=max_optimization_time_seconds,
                max_report_age_minutes=eff_report_age,
                max_resource_staleness_minutes=eff_res_age,
            )
            stages.append(
                StageOutcome(
                    stage_name="3_compatibility_distance_and_batch_build",
                    status="PASS",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"Built OptimizationRequest for {len(opt_request.patients)} patient(s) "
                        f"across {len(opt_request.hospitals)} hospital(s)."
                    ),
                )
            )
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="3_compatibility_distance_and_batch_build",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"BATCH_BUILD_FAILURE:{type(exc).__name__}: {exc}")
            return build_report(
                "COMPONENT_FAILURE_ESCALATED", len(valid_requests), rejected_requests, True
            )

        # --- Stage 4: Deterministic Shared Resource Constraints ---
        t0 = time.monotonic()
        try:
            c_report = build_resource_constraints(opt_request)
            warnings.extend(c_report.warnings)
            if not c_report.is_feasible_input:
                has_stale = any(
                    "STALE_RESOURCE_DATA" in e or "FUTURE_RESOURCE_TIMESTAMP" in e
                    for e in c_report.validation_errors
                )
                stages.append(
                    StageOutcome(
                        stage_name="4_resource_constraint_builder",
                        status="FAILED",
                        duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                        message=f"Constraint validation failed: {c_report.validation_errors[:3]}",
                    )
                )
                warnings.extend(c_report.validation_errors)
                return build_report(
                    "DATA_STALE_ESCALATED" if has_stale else "COMPONENT_FAILURE_ESCALATED",
                    len(valid_requests),
                    rejected_requests,
                    True,
                )
            stages.append(
                StageOutcome(
                    stage_name="4_resource_constraint_builder",
                    status="PASS",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"Prepared {len(c_report.shared_resource_constraints)} shared resource constraint(s); "
                        f"{len(c_report.rejected_patient_hospital_pairs)} pair(s) rejected."
                    ),
                )
            )
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="4_resource_constraint_builder",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"CONSTRAINT_BUILDER_FAILURE:{type(exc).__name__}: {exc}")
            return build_report(
                "COMPONENT_FAILURE_ESCALATED", len(valid_requests), rejected_requests, True
            )

        # --- Stage 5: Multi-Patient Optimization Solver ---
        t0 = time.monotonic()
        try:
            opt_result = self._solver_fn(opt_request, c_report)
            if not isinstance(opt_result, OptimizationResult):
                raise TypeError(
                    f"solver_fn must return OptimizationResult, got {type(opt_result).__name__}."
                )
            warnings.extend(opt_result.warnings)
            stage5_ok = opt_result.optimization_status in (
                OptimizationStatus.OPTIMAL,
                OptimizationStatus.FEASIBLE,
                OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS,
            )
            stages.append(
                StageOutcome(
                    stage_name="5_multi_patient_optimization",
                    status="PASS" if stage5_ok else "FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"status={opt_result.optimization_status.value}, "
                        f"assigned={len(opt_result.patient_assignments)}, "
                        f"unassigned={len(opt_result.unassigned_patients)}."
                    ),
                )
            )
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="5_multi_patient_optimization",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"SOLVER_FAILURE:{type(exc).__name__}: {exc}")
            return build_report(
                "COMPONENT_FAILURE_ESCALATED", len(valid_requests), rejected_requests, True
            )

        # --- Stage 6: Resource Conflict Analysis ---
        t0 = time.monotonic()
        try:
            conflict_report = analyze_resource_conflicts(opt_request, c_report, opt_result)
            warnings.extend(conflict_report.warnings)
            stages.append(
                StageOutcome(
                    stage_name="6_resource_conflict_analysis",
                    status="PASS",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"contested={len(conflict_report.contested_resources)}, "
                        f"restricted_assignments={len(conflict_report.restricted_hospital_assignments)}."
                    ),
                )
            )
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="6_resource_conflict_analysis",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"CONFLICT_ANALYSIS_FAILURE:{type(exc).__name__}: {exc}")
            return build_report(
                "COMPONENT_FAILURE_ESCALATED", len(valid_requests), rejected_requests, True
            )

        # --- Stage 7: Unassigned Patient Escalation Report ---
        t0 = time.monotonic()
        try:
            esc_report = build_escalation_report(
                request=opt_request,
                constraint_report=c_report,
                result=opt_result,
                conflict_report=conflict_report,
                generated_at_utc=gen_ts,
            )
            warnings.extend(esc_report.warnings)
            stages.append(
                StageOutcome(
                    stage_name="7_unassigned_patient_escalation",
                    status="PASS",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=(
                        f"escalation_required={esc_report.escalation_required}, "
                        f"total_unassigned={esc_report.total_unassigned}."
                    ),
                )
            )
        except Exception as exc:
            stages.append(
                StageOutcome(
                    stage_name="7_unassigned_patient_escalation",
                    status="FAILED",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
            warnings.append(f"ESCALATION_FAILURE:{type(exc).__name__}: {exc}")
            return build_report(
                "COMPONENT_FAILURE_ESCALATED", len(valid_requests), rejected_requests, True
            )

        # Determine final pipeline status strictly from verified stage outcomes.
        if opt_result.optimization_status == OptimizationStatus.STALE_DATA_REJECTED:
            p_status: PipelineStatus = "DATA_STALE_ESCALATED"
            esc_req = True
        elif opt_result.optimization_status == OptimizationStatus.SOLVER_TIMEOUT:
            p_status = "SOLVER_TIMEOUT_ESCALATED"
            esc_req = True
        elif opt_result.optimization_status in (
            OptimizationStatus.SOLVER_ERROR,
            OptimizationStatus.INVALID_REQUEST,
            OptimizationStatus.INFEASIBLE,
        ):
            p_status = "COMPONENT_FAILURE_ESCALATED"
            esc_req = True
        elif opt_result.optimization_status == OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS or (
            len(opt_result.patient_assignments) == 0
        ):
            p_status = "NO_SUITABLE_ASSIGNMENTS"
            esc_req = True
        elif len(opt_result.unassigned_patients) > 0 or bool(rejected_requests):
            p_status = "PARTIAL_RECOMMENDED_WITH_ESCALATION"
            esc_req = True
        else:
            p_status = "RECOMMENDED"
            esc_req = bool(conflict_report.restricted_hospital_assignments)

        return build_report(p_status, len(valid_requests), rejected_requests, esc_req)


def run_batch_dispatch_pipeline(
    optimization_id: str,
    raw_requests: Sequence[Union[PatientDispatchRequest, Mapping[str, Any]]],
    report_source: Optional[ReportSource] = None,
    as_of_timestamp_utc: Optional[datetime] = None,
    optimization_objective: OptimizationObjective = OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
    max_optimization_time_seconds: float = 10.0,
    max_report_age_minutes: int = DEFAULT_MAX_REPORT_AGE_MINUTES,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    phase3_agent: Optional[HospitalIntelligenceAgent] = None,
    solver_fn: Optional[SolverFn] = None,
    generated_at_utc: Optional[datetime] = None,
) -> BatchDispatchRecommendationReport:
    """Convenience entrypoint wrapping ``BatchDispatchPipeline.run``."""
    pipeline = BatchDispatchPipeline(
        phase3_agent=phase3_agent,
        solver_fn=solver_fn,
        default_max_report_age_minutes=max_report_age_minutes,
        default_max_resource_staleness_minutes=max_resource_staleness_minutes,
    )
    return pipeline.run(
        optimization_id=optimization_id,
        raw_requests=raw_requests,
        report_source=report_source,
        as_of_timestamp_utc=as_of_timestamp_utc,
        optimization_objective=optimization_objective,
        max_optimization_time_seconds=max_optimization_time_seconds,
        max_report_age_minutes=max_report_age_minutes,
        max_resource_staleness_minutes=max_resource_staleness_minutes,
        generated_at_utc=generated_at_utc,
    )


def save_batch_recommendation_report(
    report: BatchDispatchRecommendationReport,
    output_path: Path,
) -> Path:
    """Persist a Pydantic-validated batch report to JSON (refuses ``mediflow_output/``)."""
    if not isinstance(report, BatchDispatchRecommendationReport):
        raise TypeError(
            f"Expected BatchDispatchRecommendationReport, got {type(report).__name__}."
        )
    validated = BatchDispatchRecommendationReport.model_validate(
        report.model_dump(mode="python")
    )
    target = Path(output_path).resolve()
    if "mediflow_output" in {part.lower() for part in target.parts}:
        raise ValueError(
            f"Refusing to write batch recommendation report inside read-only mediflow_output directory: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(validated.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    return target


def load_batch_recommendation_report(input_path: Path) -> BatchDispatchRecommendationReport:
    """Load and strictly validate a ``BatchDispatchRecommendationReport`` from JSON."""
    source = Path(input_path)
    if not source.is_file():
        raise FileNotFoundError(f"Batch recommendation report not found: {source}")
    return BatchDispatchRecommendationReport.model_validate_json(
        source.read_text(encoding="utf-8")
    )
