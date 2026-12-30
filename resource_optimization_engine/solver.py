"""Phase 5 Step 5.3/5.4: Google OR-Tools CP-SAT Multi-Patient Optimization Solver.

Formulation:
- Binary decision variables ``x[emergency_id, hospital_id] in {0, 1}`` created
  ONLY for medically compatible, feasible patient-hospital pairs prepared by
  ``resource_constraints.build_resource_constraints(request)``.
  Decision variables are keyed by ``(emergency_id, hospital_id)`` (not
  ``patient_id``) so a single patient with two distinct emergencies never collides.
- Patient assignment constraints:
    sum_{h in feasible(e)} x[e, h] <= 1   for every emergency e
- Shared hospital resource constraints:
    sum_{e} demand(e, r) * x[e, h] <= capacity(h, r)
    for every hospital h and resource r in the 11 Phase 3/5 resource dimensions.
- Lexicographic objective modes:
    * ``MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST`` (default):
        Stage 1: Maximize total assigned emergencies.
        Stage 2: Lock Stage 1 optimal count; maximize sum of clinician-confirmed
                 severity weights (low=1, moderate=2, high=3, critical=4).
        Stage 3: Lock Stage 1 count and Stage 2 severity sum; minimize total scaled
                 integer travel cost (COST_SCALE_FACTOR = 100, i.e., 0.01 cost units).
        Stage 4: Lock Stage 1 count, Stage 2 severity sum, and Stage 3 travel cost;
                 maximize assignments to ``Operational`` hospitals over
                 ``Temporarily Limited`` hospitals (pure final tie-breaker).
    * ``PRIORITY_WEIGHTED_MINIMIZE_COST``:
        Executes the same strict 4-stage lexicographic order so travel cost or
        status can NEVER override assignment count or clinician-confirmed severity.
    * ``MINIMIZE_TOTAL_COST``:
        Stage 1: Maximize total assigned emergencies.
        Stage 2 (skipped): No severity tie-break stage.
        Stage 3: Lock Stage 1 optimal count; minimize total scaled travel cost.
        Stage 4: Lock Stage 1 count and Stage 3 travel cost; prefer ``Operational``
                 hospitals over ``Temporarily Limited`` hospitals on exact ties.
- Incomplete travel_cost mappings for feasible compatible pairs are rejected
  outright (never defaulted to 0.0).

Safety invariants:
- Never modifies Phases 1–4 or ``schemas.py`` / ``resource_constraints.py``.
- Never uses forecasted occupancy as confirmed capacity.
- Never assigns patients to incompatible or ``Completely Unavailable`` hospitals.
- Respects ``Temporarily Limited`` 50% dispatch capacity restrictions.
- Never automatically allocates patients, reserves beds, or dispatches ambulances.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from .resource_constraints import (
    RESOURCE_NAMES,
    ResourceConstraintReport,
    build_resource_constraints,
)
from .schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    HospitalTravelCost,
    OptimizationObjective,
    OptimizationPatient,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    ResourceUtilization,
    SeverityLevel,
    SolverStatus,
    UnassignedPatient,
)

DEFAULT_RANDOM_SEED = 20261226
COST_SCALE_FACTOR = 100  # Exact integer scaling for CP-SAT (0.01 cost units).

SEVERITY_PRIORITY_WEIGHTS: Dict[SeverityLevel, int] = {
    SeverityLevel.LOW: 1,
    SeverityLevel.MODERATE: 2,
    SeverityLevel.HIGH: 3,
    SeverityLevel.CRITICAL: 4,
}


def _map_solver_status(cp_status: int) -> SolverStatus:
    if cp_status == cp_model.OPTIMAL:
        return SolverStatus.OPTIMAL
    if cp_status == cp_model.FEASIBLE:
        return SolverStatus.FEASIBLE
    if cp_status == cp_model.INFEASIBLE:
        return SolverStatus.INFEASIBLE
    if cp_status == cp_model.MODEL_INVALID:
        return SolverStatus.MODEL_INVALID
    return SolverStatus.UNKNOWN


def _configure_solver(max_time_seconds: float, random_seed: int) -> cp_model.CpSolver:
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.0, float(max_time_seconds))
    solver.parameters.random_seed = int(random_seed)
    # Single worker ensures deterministic search order across runs.
    solver.parameters.num_search_workers = 1
    return solver


def _build_utilization_and_validation(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
    assignments: List[PatientAssignment],
) -> Tuple[List[HospitalResourceUtilization], ConstraintValidationSummary]:
    """Independently verify all hard constraints and compute exact resource accounting."""
    pat_map = {p.emergency_id: p for p in request.patients}
    h_const_map = {h.hospital_id: h for h in constraint_report.hospital_capacity_constraints}
    p_const_map = {p.emergency_id: p for p in constraint_report.patient_eligibility_constraints}

    allocated_by_h: Dict[str, Dict[str, int]] = {
        h.hospital_id: {r: 0 for r in RESOURCE_NAMES}
        for h in constraint_report.hospital_capacity_constraints
    }
    assigned_count_by_h: Dict[str, int] = {
        h.hospital_id: 0 for h in constraint_report.hospital_capacity_constraints
    }

    violations: List[str] = []
    seen_eids = set()
    no_dup = True
    only_compat = True
    no_unavail = True
    limited_ok = True
    no_over = True

    for asn in assignments:
        eid = asn.emergency_id
        hid = asn.assigned_hospital_id
        if eid in seen_eids:
            no_dup = False
            violations.append(f"DUPLICATE_PATIENT_ASSIGNMENT:{eid}")
        seen_eids.add(eid)

        h_c = h_const_map.get(hid)
        p_c = p_const_map.get(eid)
        if h_c is None or p_c is None:
            only_compat = False
            violations.append(f"UNKNOWN_ASSIGNMENT_ENTITY:{eid}->{hid}")
            continue
        if hid not in p_c.feasible_hospital_ids:
            only_compat = False
            violations.append(f"INCOMPATIBLE_ASSIGNMENT:{eid}->{hid}")
        if h_c.operating_status == "Completely Unavailable" or not h_c.accepts_assignments:
            no_unavail = False
            violations.append(f"UNAVAILABLE_HOSPITAL_ASSIGNMENT:{eid}->{hid}")
        if h_c.operating_status == "Temporarily Limited" and h_c.dispatch_capacity_factor > 0.50:
            limited_ok = False
            violations.append(f"LIMITED_CAPACITY_VIOLATION:{hid}")

        assigned_count_by_h[hid] += 1
        for res_name in RESOURCE_NAMES:
            allocated_by_h[hid][res_name] += p_c.resource_demands[res_name]

    utilization_list: List[HospitalResourceUtilization] = []
    for h_c in sorted(constraint_report.hospital_capacity_constraints, key=lambda x: x.hospital_id):
        hid = h_c.hospital_id
        alloc = allocated_by_h[hid]

        def make_util(res_name: str) -> ResourceUtilization:
            nonlocal no_over
            avail = int(h_c.capacities[res_name])
            used = int(alloc[res_name])
            if used > avail:
                no_over = False
                violations.append(f"OVER_ALLOCATION:{hid}:{res_name}:{used}>{avail}")
                used_clamped = avail
            else:
                used_clamped = used
            remaining = avail - used_clamped
            ratio = round(used_clamped / avail, 4) if avail > 0 else 0.0
            return ResourceUtilization(
                available=avail,
                allocated=used_clamped,
                remaining=remaining,
                utilization_ratio=ratio,
            )

        utilization_list.append(
            HospitalResourceUtilization(
                hospital_id=hid,
                operating_status=h_c.operating_status,  # type: ignore[arg-type]
                assigned_patient_count=assigned_count_by_h[hid],
                general_beds=make_util("general_beds"),
                icu_beds=make_util("icu_beds"),
                emergency_beds=make_util("emergency_beds"),
                ventilators=make_util("ventilators"),
                doctors=make_util("doctors"),
                nurses=make_util("nurses"),
                emergency_teams=make_util("emergency_teams"),
                cardiologists=make_util("cardiologists_on_duty"),
                neurologists=make_util("neurologists_on_duty"),
                orthopaedic_specialists=make_util("orthopaedic_specialists_on_duty"),
                trauma_specialists=make_util("trauma_specialists_on_duty"),
            )
        )

    # Confirm patient map unused check isn't hiding missing entries.
    _ = pat_map
    summary = ConstraintValidationSummary(
        all_constraints_satisfied=(len(violations) == 0),
        no_over_allocation=no_over,
        only_compatible_assignments=only_compat,
        no_unavailable_hospital_assignments=no_unavail,
        limited_capacity_restrictions_respected=limited_ok,
        no_duplicate_patient_assignments=no_dup,
        violations=violations,
    )
    return utilization_list, summary


def _build_base_model(
    constraint_report: ResourceConstraintReport,
) -> Tuple[cp_model.CpModel, Dict[Tuple[str, str], cp_model.IntVar]]:
    """Create binary decision variables ONLY for feasible compatible pairs and add hard constraints."""
    model = cp_model.CpModel()
    x: Dict[Tuple[str, str], cp_model.IntVar] = {}

    for p_c in constraint_report.patient_eligibility_constraints:
        for hid in p_c.feasible_hospital_ids:
            x[(p_c.emergency_id, hid)] = model.new_bool_var(f"x_{p_c.emergency_id}_{hid}")

    # Patient assignment constraint: at most one hospital per patient.
    for p_c in constraint_report.patient_eligibility_constraints:
        vars_for_p = [x[(p_c.emergency_id, hid)] for hid in p_c.feasible_hospital_ids]
        if vars_for_p:
            model.add(sum(vars_for_p) <= 1)

    # Shared hospital resource constraints from Step 5.2 (exact demands & capacities).
    for sc in constraint_report.shared_resource_constraints:
        terms = [
            demand * x[(eid, sc.hospital_id)]
            for eid, demand in sc.patient_demands.items()
            if (eid, sc.hospital_id) in x
        ]
        if terms:
            model.add(sum(terms) <= sc.capacity)

    return model, x


def _extract_solution(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
    chosen_pairs: Dict[str, str],
    missing_cost_warnings: List[str],
) -> Tuple[List[PatientAssignment], List[UnassignedPatient], float]:
    pat_map = {p.emergency_id: p for p in request.patients}
    h_const_map = {h.hospital_id: h for h in constraint_report.hospital_capacity_constraints}
    p_const_map = {p.emergency_id: p for p in constraint_report.patient_eligibility_constraints}

    assignments: List[PatientAssignment] = []
    unassigned: List[UnassignedPatient] = []
    total_cost = 0.0

    for p_c in constraint_report.patient_eligibility_constraints:
        eid = p_c.emergency_id
        pat = pat_map[eid]
        if eid in chosen_pairs:
            hid = chosen_pairs[eid]
            h_c = h_const_map[hid]
            tc_obj: Optional[HospitalTravelCost] = pat.travel_cost_map().get(hid)
            if tc_obj is not None:
                dist_km = tc_obj.distance_km
                travel_time = tc_obj.travel_time_minutes
                cost = tc_obj.travel_cost
                is_straight = tc_obj.is_straight_line_distance
            else:
                dist_km = 0.0
                travel_time = None
                cost = 0.0
                is_straight = True
            total_cost += cost
            notes = ["HUMAN_APPROVAL_REQUIRED_BEFORE_ALLOCATION"]
            if h_c.operating_status == "Temporarily Limited":
                notes.append(
                    f"TEMPORARILY_LIMITED_50_PERCENT_CAP_APPLIED:factor={h_c.dispatch_capacity_factor:.2f}"
                )
            if is_straight:
                notes.append("STRAIGHT_LINE_DISTANCE_NOT_ROAD_TRAVEL_TIME")
            assignments.append(
                PatientAssignment(
                    patient_id=pat.patient_id,
                    emergency_id=eid,
                    assigned_hospital_id=hid,
                    operating_status=h_c.operating_status,  # type: ignore[arg-type]
                    required_bed_type=pat.required_bed_type,
                    uses_icu=(p_const_map[eid].resource_demands["icu_beds"] > 0),
                    uses_ventilator=(p_const_map[eid].resource_demands["ventilators"] > 0),
                    distance_km=dist_km,
                    travel_time_minutes=travel_time,
                    travel_cost=cost,
                    is_straight_line_distance=is_straight,
                    assignment_notes=notes,
                )
            )
        else:
            reasons = (
                ["NO_COMPATIBLE_OR_SUFFICIENT_HOSPITAL"]
                if not p_c.feasible_hospital_ids
                else ["UNASSIGNED_DUE_TO_SHARED_RESOURCE_CAPACITY_CONSTRAINTS"]
            )
            unassigned.append(
                UnassignedPatient(
                    patient_id=pat.patient_id,
                    emergency_id=eid,
                    clinician_confirmed_severity=pat.clinician_confirmed_severity,
                    reasons=reasons,
                )
            )

    _ = missing_cost_warnings
    return assignments, unassigned, round(total_cost, 4)


def _validate_constraint_report_identity(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
) -> List[str]:
    """Verify a pre-built ResourceConstraintReport belongs exactly to ``request``."""
    errors: List[str] = []
    if constraint_report.optimization_id != request.optimization_id:
        errors.append(
            f"CONSTRAINT_REPORT_ID_MISMATCH:"
            f"report={constraint_report.optimization_id}!=request={request.optimization_id}"
        )
    req_eids = {p.emergency_id for p in request.patients}
    rep_eids = {p.emergency_id for p in constraint_report.patient_eligibility_constraints}
    if req_eids != rep_eids:
        errors.append(
            f"CONSTRAINT_REPORT_PATIENT_MISMATCH:"
            f"missing={sorted(req_eids - rep_eids)},extra={sorted(rep_eids - req_eids)}"
        )
    req_hids = {h.hospital_id for h in request.hospitals}
    rep_hids = {h.hospital_id for h in constraint_report.hospital_capacity_constraints}
    if req_hids != rep_hids:
        errors.append(
            f"CONSTRAINT_REPORT_HOSPITAL_MISMATCH:"
            f"missing={sorted(req_hids - rep_hids)},extra={sorted(rep_hids - req_hids)}"
        )
    return errors


def _build_rejected_result(
    request: OptimizationRequest,
    constraint_report: ResourceConstraintReport,
    opt_status: OptimizationStatus,
    violations: List[str],
    warnings: List[str],
    include_utilization: bool = True,
) -> OptimizationResult:
    all_warnings = list(dict.fromkeys([*warnings, *violations]))
    unassigned = [
        UnassignedPatient(
            patient_id=p.patient_id,
            emergency_id=p.emergency_id,
            clinician_confirmed_severity=p.clinician_confirmed_severity,
            reasons=["INPUT_VALIDATION_FAILED", *violations[:3]],
        )
        for p in sorted(request.patients, key=lambda item: item.emergency_id)
    ]
    util_list: List[HospitalResourceUtilization] = []
    if include_utilization:
        util_list, _ = _build_utilization_and_validation(request, constraint_report, [])
    return OptimizationResult(
        optimization_id=request.optimization_id,
        optimization_status=opt_status,
        solver_status=SolverStatus.NOT_RUN,
        objective_value=None,
        patient_assignments=[],
        unassigned_patients=unassigned,
        hospital_resource_utilization=util_list,
        constraint_validation_summary=ConstraintValidationSummary(
            all_constraints_satisfied=False,
            no_over_allocation=True,
            only_compatible_assignments=True,
            no_unavailable_hospital_assignments=True,
            limited_capacity_restrictions_respected=not any(
                "TEMPORARILY_LIMITED_CAP_EXCEEDED" in e for e in violations
            ),
            no_duplicate_patient_assignments=True,
            violations=violations,
        ),
        warnings=all_warnings,
        generated_timestamp_utc=datetime.now(timezone.utc),
    )


def solve_optimization(
    request: OptimizationRequest,
    constraint_report: Optional[ResourceConstraintReport] = None,
    random_seed: int = DEFAULT_RANDOM_SEED,
) -> OptimizationResult:
    """Solve multi-patient hospital assignment using deterministic staged OR-Tools CP-SAT.

    Decision variables are keyed by ``(emergency_id, hospital_id)``.
    """
    if not isinstance(request, OptimizationRequest):
        raise TypeError(f"Expected OptimizationRequest, got {type(request).__name__}.")

    c_report = (
        constraint_report
        if constraint_report is not None
        else build_resource_constraints(request)
    )
    warnings: List[str] = list(c_report.warnings)
    warnings.append(
        "HUMAN_APPROVAL_REQUIRED: Optimization output is decision support only; no beds reserved or ambulances dispatched."
    )
    if request.optimization_objective == OptimizationObjective.MINIMIZE_TOTAL_COST:
        warnings.append(
            "OBJECTIVE_PRIORITY: MINIMIZE_TOTAL_COST -> Stage 1 max assigned emergencies -> Stage 3 min scaled travel cost -> Stage 4 prefer Operational on exact ties (severity stage skipped)."
        )
    else:
        warnings.append(
            f"OBJECTIVE_PRIORITY: {request.optimization_objective.value} -> Stage 1 max assigned emergencies -> Stage 2 max clinician-confirmed severity -> Stage 3 min scaled travel cost -> Stage 4 prefer Operational on exact ties."
        )

    now_utc = datetime.now(timezone.utc)

    # Reject mismatched pre-built constraint reports before touching solver.
    identity_errors = _validate_constraint_report_identity(request, c_report)
    if identity_errors:
        return _build_rejected_result(
            request=request,
            constraint_report=c_report,
            opt_status=OptimizationStatus.INVALID_REQUEST,
            violations=identity_errors,
            warnings=warnings,
            include_utilization=False,
        )

    # Reject stale, negative, missing, or otherwise invalid inputs before building CP-SAT model.
    if not c_report.is_feasible_input:
        has_stale = any(
            "STALE_RESOURCE_DATA" in e or "FUTURE_RESOURCE_TIMESTAMP" in e
            for e in c_report.validation_errors
        )
        opt_status = (
            OptimizationStatus.STALE_DATA_REJECTED if has_stale else OptimizationStatus.INVALID_REQUEST
        )
        return _build_rejected_result(
            request=request,
            constraint_report=c_report,
            opt_status=opt_status,
            violations=list(c_report.validation_errors),
            warnings=warnings,
            include_utilization=True,
        )

    # Fast-exit when zero feasible (emergency, hospital) pairs exist.
    model, x = _build_base_model(c_report)
    if not x:
        warnings.append("NO_COMPATIBLE_ASSIGNMENTS: Zero feasible patient-hospital pairs exist.")
        unassigned = [
            UnassignedPatient(
                patient_id=p.patient_id,
                emergency_id=p.emergency_id,
                clinician_confirmed_severity=p.clinician_confirmed_severity,
                reasons=["NO_COMPATIBLE_OR_SUFFICIENT_HOSPITAL"],
            )
            for p in sorted(request.patients, key=lambda item: item.emergency_id)
        ]
        util_list, val_summary = _build_utilization_and_validation(request, c_report, [])
        return OptimizationResult(
            optimization_id=request.optimization_id,
            optimization_status=OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS,
            solver_status=SolverStatus.NOT_RUN,
            objective_value=0.0,
            patient_assignments=[],
            unassigned_patients=unassigned,
            hospital_resource_utilization=util_list,
            constraint_validation_summary=val_summary,
            warnings=list(dict.fromkeys(warnings)),
            generated_timestamp_utc=now_utc,
        )

    # Precompute integer scaled travel costs; REJECT any missing cost (never default to 0.0!).
    pat_map = {p.emergency_id: p for p in request.patients}
    scaled_costs: Dict[Tuple[str, str], int] = {}
    missing_cost_errors: List[str] = []
    for (eid, hid) in sorted(x.keys()):
        tc_obj = pat_map[eid].travel_cost_map().get(hid)
        if tc_obj is None:
            missing_cost_errors.append(f"MISSING_TRAVEL_COST:{eid}:{hid}")
        else:
            scaled_costs[(eid, hid)] = int(round(tc_obj.travel_cost * COST_SCALE_FACTOR))
    if missing_cost_errors:
        return _build_rejected_result(
            request=request,
            constraint_report=c_report,
            opt_status=OptimizationStatus.INVALID_REQUEST,
            violations=missing_cost_errors,
            warnings=warnings,
            include_utilization=True,
        )
    missing_cost_warnings: List[str] = []

    severity_terms = [
        SEVERITY_PRIORITY_WEIGHTS[pat_map[eid].clinician_confirmed_severity] * var
        for (eid, _hid), var in x.items()
    ]
    h_const_map = {h.hospital_id: h for h in c_report.hospital_capacity_constraints}
    operational_terms = [
        var
        for (_eid, hid), var in x.items()
        if h_const_map[hid].operating_status == "Operational"
    ]
    assigned_expr = sum(x.values())
    severity_expr = sum(severity_terms)
    cost_expr = sum(scaled_costs[key] * var for key, var in x.items())
    operational_expr = sum(operational_terms) if operational_terms else None

    def run_stage4_operational_tiebreak(
        locked_cost: int,
        current_chosen: Dict[str, str],
        is_opt: bool,
        cur_status: SolverStatus,
    ) -> Tuple[Dict[str, str], bool, SolverStatus]:
        """Prefer Operational over Temporarily Limited ONLY when count, severity, and cost tie."""
        if operational_expr is None:
            return current_chosen, is_opt, cur_status
        model.add(cost_expr == locked_cost)
        model.clear_hints()
        for key, var in x.items():
            model.add_hint(var, 1 if current_chosen.get(key[0]) == key[1] else 0)
        model.maximize(operational_expr)
        solver4 = _configure_solver(remaining_budget(), random_seed)
        status4 = solver4.solve(model)
        if status4 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return (
                extract_chosen(solver4),
                is_opt and (status4 == cp_model.OPTIMAL),
                _map_solver_status(status4),
            )
        warnings.append(
            f"STAGE4_STATUS_TIEBREAK_TIMED_OUT_USING_STAGE3_SOLUTION:{_map_solver_status(status4).value}"
        )
        return current_chosen, False, SolverStatus.FEASIBLE

    deadline = time.monotonic() + float(request.max_optimization_time_seconds)

    def remaining_budget() -> float:
        return max(0.0, deadline - time.monotonic())

    def extract_chosen(solver: cp_model.CpSolver) -> Dict[str, str]:
        return {
            eid: hid
            for (eid, hid) in sorted(x.keys())
            if solver.value(x[(eid, hid)]) == 1
        }

    # --- Stage 1: Maximize number of assigned patients ---
    model.maximize(assigned_expr)
    solver1 = _configure_solver(remaining_budget(), random_seed)
    status1 = solver1.solve(model)

    if status1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        mapped = _map_solver_status(status1)
        opt_status = (
            OptimizationStatus.INFEASIBLE
            if mapped == SolverStatus.INFEASIBLE
            else OptimizationStatus.SOLVER_TIMEOUT
            if mapped == SolverStatus.UNKNOWN
            else OptimizationStatus.SOLVER_ERROR
        )
        warnings.append(f"STAGE1_SOLVE_FAILED:solver_status={mapped.value}")
        unassigned = [
            UnassignedPatient(
                patient_id=p.patient_id,
                emergency_id=p.emergency_id,
                clinician_confirmed_severity=p.clinician_confirmed_severity,
                reasons=[f"SOLVER_DID_NOT_FIND_SOLUTION:{mapped.value}"],
            )
            for p in sorted(request.patients, key=lambda item: item.emergency_id)
        ]
        util_list, val_summary = _build_utilization_and_validation(request, c_report, [])
        return OptimizationResult(
            optimization_id=request.optimization_id,
            optimization_status=opt_status,
            solver_status=mapped,
            objective_value=None,
            patient_assignments=[],
            unassigned_patients=unassigned,
            hospital_resource_utilization=util_list,
            constraint_validation_summary=val_summary,
            warnings=list(dict.fromkeys(warnings)),
            generated_timestamp_utc=datetime.now(timezone.utc),
        )

    best_assigned = int(round(solver1.objective_value))
    best_chosen = extract_chosen(solver1)
    overall_optimal = (status1 == cp_model.OPTIMAL)
    final_solver_status = _map_solver_status(status1)

    # Support optional objective modes transparently while always keeping Stage 1 locked first.
    if request.optimization_objective in (
        OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST,
        OptimizationObjective.PRIORITY_WEIGHTED_MINIMIZE_COST,
    ):
        # --- Stage 2: Lock assigned count; maximize clinician-confirmed severity sum ---
        model.add(assigned_expr == best_assigned)
        model.clear_hints()
        for key, var in x.items():
            model.add_hint(var, 1 if best_chosen.get(key[0]) == key[1] else 0)
        model.maximize(severity_expr)
        solver2 = _configure_solver(remaining_budget(), random_seed)
        status2 = solver2.solve(model)

        if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            best_severity = int(round(solver2.objective_value))
            best_chosen = extract_chosen(solver2)
            overall_optimal = overall_optimal and (status2 == cp_model.OPTIMAL)
            final_solver_status = _map_solver_status(status2)

            # --- Stage 3: Lock assigned count & severity; minimize scaled travel cost ---
            model.add(severity_expr == best_severity)
            model.clear_hints()
            for key, var in x.items():
                model.add_hint(var, 1 if best_chosen.get(key[0]) == key[1] else 0)
            model.minimize(cost_expr)
            solver3 = _configure_solver(remaining_budget(), random_seed)
            status3 = solver3.solve(model)

            if status3 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                best_cost = int(round(solver3.objective_value))
                best_chosen = extract_chosen(solver3)
                overall_optimal = overall_optimal and (status3 == cp_model.OPTIMAL)
                final_solver_status = _map_solver_status(status3)
                best_chosen, overall_optimal, final_solver_status = run_stage4_operational_tiebreak(
                    best_cost, best_chosen, overall_optimal, final_solver_status
                )
            else:
                overall_optimal = False
                final_solver_status = SolverStatus.FEASIBLE
                warnings.append(
                    f"STAGE3_COST_TIMED_OUT_USING_STAGE2_SOLUTION:{_map_solver_status(status3).value}"
                )
        else:
            overall_optimal = False
            final_solver_status = SolverStatus.FEASIBLE
            warnings.append(
                f"STAGE2_SEVERITY_TIMED_OUT_USING_STAGE1_SOLUTION:{_map_solver_status(status2).value}"
            )
    else:
        # MINIMIZE_TOTAL_COST: still respect Stage 1 (max assigned) before minimizing cost.
        model.add(assigned_expr == best_assigned)
        model.clear_hints()
        for key, var in x.items():
            model.add_hint(var, 1 if best_chosen.get(key[0]) == key[1] else 0)
        model.minimize(cost_expr)
        solver_cost = _configure_solver(remaining_budget(), random_seed)
        status_cost = solver_cost.solve(model)
        if status_cost in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            best_cost = int(round(solver_cost.objective_value))
            best_chosen = extract_chosen(solver_cost)
            overall_optimal = overall_optimal and (status_cost == cp_model.OPTIMAL)
            final_solver_status = _map_solver_status(status_cost)
            best_chosen, overall_optimal, final_solver_status = run_stage4_operational_tiebreak(
                best_cost, best_chosen, overall_optimal, final_solver_status
            )
        else:
            overall_optimal = False
            final_solver_status = SolverStatus.FEASIBLE
            warnings.append(
                f"COST_STAGE_TIMED_OUT_USING_STAGE1_SOLUTION:{_map_solver_status(status_cost).value}"
            )

    assignments, unassigned, total_cost = _extract_solution(
        request, c_report, best_chosen, missing_cost_warnings
    )
    util_list, val_summary = _build_utilization_and_validation(request, c_report, assignments)

    if not val_summary.all_constraints_satisfied:
        opt_status = OptimizationStatus.SOLVER_ERROR
        warnings.extend(val_summary.violations)
    elif overall_optimal:
        opt_status = OptimizationStatus.OPTIMAL
        final_solver_status = SolverStatus.OPTIMAL
    else:
        opt_status = OptimizationStatus.FEASIBLE
        final_solver_status = SolverStatus.FEASIBLE

    if unassigned:
        warnings.append(
            f"UNASSIGNED_PATIENTS_REQUIRE_ESCALATION:{len(unassigned)}"
        )

    return OptimizationResult(
        optimization_id=request.optimization_id,
        optimization_status=opt_status,
        solver_status=final_solver_status,
        objective_value=total_cost,
        patient_assignments=assignments,
        unassigned_patients=unassigned,
        hospital_resource_utilization=util_list,
        constraint_validation_summary=val_summary,
        warnings=list(dict.fromkeys(warnings)),
        generated_timestamp_utc=datetime.now(timezone.utc),
    )
