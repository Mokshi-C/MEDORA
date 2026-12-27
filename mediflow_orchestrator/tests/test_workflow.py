"""Phase 6 Step 6.7: Comprehensive LangGraph Orchestration Verification Tests.

Cleanly split into:
1. ``TestOrchestratorPurePython`` — Zero LangGraph/OR-Tools native DLL dependency.
   Drives all 8 real node functions through the exact conditional routers, using
   injectable ``solver_fn``, ``interrupt_fn``, and ``clock_fn`` so every safety,
   routing, interruption, staleness-reassessment, and checkpoint rule runs locally.
2. ``TestLangGraphCompiled`` — Real compiled LangGraph ``StateGraph`` + ``MemorySaver``
   + native ``interrupt()`` / ``Command(resume=...)`` (runs in Google Colab; auto-skipped
   on Windows hosts where Application Control blocks ``uuid-utils`` / ``meteorjson``).
3. ``TestLangGraphWithRealORTools`` — Real LangGraph + real OR-Tools CP-SAT in Colab.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mediflow_orchestrator.checkpoint import (
    DuplicateWorkflowExecutionError,
    WorkflowExecutionRegistry,
    deserialize_workflow_state,
    load_checkpoint_snapshot,
    load_orchestrated_report,
    save_checkpoint_snapshot,
    save_orchestrated_report,
    serialize_workflow_state,
)
from mediflow_orchestrator.graph import (
    build_mediflow_graph,
    resume_workflow,
    route_after_emergency_intelligence,
    route_after_hospital_intelligence,
    route_after_human_approval,
    route_after_intelligent_dispatch,
    route_after_resource_optimization,
    start_workflow,
)
from mediflow_orchestrator.nodes import OrchestratorDependencies, make_nodes
from mediflow_orchestrator.state import (
    InvalidHumanApprovalError,
    OrchestratedDispatchReport,
    UnauthorizedReviewerError,
    build_initial_workflow_state,
)
from resource_optimization_engine.resource_constraints import RESOURCE_NAMES, ResourceConstraintReport
from resource_optimization_engine.schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    ResourceUtilization,
    SolverStatus,
    UnassignedPatient,
)

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)

_LANGGRAPH_ERROR: Optional[Exception] = None
try:
    from langgraph.graph import StateGraph as _LG_Check  # noqa: F401
except Exception as exc:  # pragma: no cover
    _LANGGRAPH_ERROR = exc

_ORTOOLS_ERROR: Optional[Exception] = None
try:
    from resource_optimization_engine.solver import solve_optimization as _real_solve
except Exception as exc:  # pragma: no cover
    _ORTOOLS_ERROR = exc


def _pat_dict(eid: str, pid: str, severity: str = "high", **overrides: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "patient_id": pid,
        "emergency_id": eid,
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": severity,
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-01",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _stub_solver(
    assign_first_k: Optional[int] = None,
    status: OptimizationStatus = OptimizationStatus.OPTIMAL,
):
    def _solve(req: OptimizationRequest, c_report: ResourceConstraintReport) -> OptimizationResult:
        if status in (OptimizationStatus.SOLVER_TIMEOUT, OptimizationStatus.SOLVER_ERROR):
            return OptimizationResult(
                optimization_id=req.optimization_id,
                optimization_status=status,
                solver_status=SolverStatus.UNKNOWN,
                objective_value=None,
                patient_assignments=[],
                unassigned_patients=[
                    UnassignedPatient(
                        patient_id=p.patient_id,
                        emergency_id=p.emergency_id,
                        clinician_confirmed_severity=p.clinician_confirmed_severity,
                        reasons=[status.value],
                    )
                    for p in req.patients
                ],
                hospital_resource_utilization=[],
                constraint_validation_summary=ConstraintValidationSummary(
                    all_constraints_satisfied=False,
                    no_over_allocation=True,
                    only_compatible_assignments=True,
                    no_unavailable_hospital_assignments=True,
                    limited_capacity_restrictions_respected=True,
                    no_duplicate_patient_assignments=True,
                    violations=[status.value],
                ),
                generated_timestamp_utc=T0,
            )

        p_map = {p.emergency_id: p for p in req.patients}
        h_map = {h.hospital_id: h for h in req.hospitals}
        elig_map = {p.emergency_id: p for p in c_report.patient_eligibility_constraints}
        assignments: List[PatientAssignment] = []
        unassigned: List[UnassignedPatient] = []
        alloc = {h.hospital_id: {r: 0 for r in RESOURCE_NAMES} for h in c_report.hospital_capacity_constraints}
        counts = {h.hospital_id: 0 for h in c_report.hospital_capacity_constraints}

        for idx, p_el in enumerate(c_report.patient_eligibility_constraints):
            pat = p_map[p_el.emergency_id]
            can_take = (assign_first_k is None or len(assignments) < assign_first_k) and bool(p_el.feasible_hospital_ids)
            chosen_hid = None
            if can_take:
                for hid in p_el.feasible_hospital_ids:
                    h_c = next(hc for hc in c_report.hospital_capacity_constraints if hc.hospital_id == hid)
                    if all(alloc[hid][r] + p_el.resource_demands[r] <= h_c.capacities[r] for r in RESOURCE_NAMES):
                        chosen_hid = hid
                        break
            if chosen_hid is not None:
                tc = next(tc for tc in pat.hospital_travel_costs if tc.hospital_id == chosen_hid)
                counts[chosen_hid] += 1
                for r in RESOURCE_NAMES:
                    alloc[chosen_hid][r] += p_el.resource_demands[r]
                assignments.append(
                    PatientAssignment(
                        patient_id=pat.patient_id,
                        emergency_id=pat.emergency_id,
                        assigned_hospital_id=chosen_hid,
                        operating_status=h_map[chosen_hid].operating_status,
                        required_bed_type=pat.required_bed_type.value,
                        uses_icu=(p_el.resource_demands["icu_beds"] > 0),
                        uses_ventilator=(p_el.resource_demands["ventilators"] > 0),
                        distance_km=tc.distance_km,
                        travel_cost=tc.travel_cost,
                    )
                )
            else:
                unassigned.append(
                    UnassignedPatient(
                        patient_id=pat.patient_id,
                        emergency_id=pat.emergency_id,
                        clinician_confirmed_severity=pat.clinician_confirmed_severity,
                        reasons=["STUB_CAPACITY_EXHAUSTED" if p_el.feasible_hospital_ids else "NO_COMPATIBLE_HOSPITAL"],
                    )
                )

        def ru(avail: int, used: int) -> ResourceUtilization:
            return ResourceUtilization(
                available=avail,
                allocated=used,
                remaining=avail - used,
                utilization_ratio=round(used / avail, 4) if avail > 0 else 0.0,
            )

        util_list = [
            HospitalResourceUtilization(
                hospital_id=hc.hospital_id,
                operating_status=hc.operating_status,  # type: ignore[arg-type]
                assigned_patient_count=counts[hc.hospital_id],
                general_beds=ru(hc.capacities["general_beds"], alloc[hc.hospital_id]["general_beds"]),
                icu_beds=ru(hc.capacities["icu_beds"], alloc[hc.hospital_id]["icu_beds"]),
                emergency_beds=ru(hc.capacities["emergency_beds"], alloc[hc.hospital_id]["emergency_beds"]),
                ventilators=ru(hc.capacities["ventilators"], alloc[hc.hospital_id]["ventilators"]),
                doctors=ru(hc.capacities["doctors"], alloc[hc.hospital_id]["doctors"]),
                nurses=ru(hc.capacities["nurses"], alloc[hc.hospital_id]["nurses"]),
                emergency_teams=ru(hc.capacities["emergency_teams"], alloc[hc.hospital_id]["emergency_teams"]),
                cardiologists=ru(hc.capacities["cardiologists_on_duty"], alloc[hc.hospital_id]["cardiologists_on_duty"]),
                neurologists=ru(hc.capacities["neurologists_on_duty"], alloc[hc.hospital_id]["neurologists_on_duty"]),
                orthopaedic_specialists=ru(hc.capacities["orthopaedic_specialists_on_duty"], alloc[hc.hospital_id]["orthopaedic_specialists_on_duty"]),
                trauma_specialists=ru(hc.capacities["trauma_specialists_on_duty"], alloc[hc.hospital_id]["trauma_specialists_on_duty"]),
            )
            for hc in c_report.hospital_capacity_constraints
        ]
        _ = elig_map
        opt_st = OptimizationStatus.OPTIMAL if assignments else OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS
        return OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=opt_st,
            solver_status=SolverStatus.OPTIMAL if assignments else SolverStatus.NOT_RUN,
            objective_value=round(sum(a.travel_cost for a in assignments), 4),
            patient_assignments=assignments,
            unassigned_patients=unassigned,
            hospital_resource_utilization=util_list,
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc=T0,
        )

    return _solve


def _merge_state(state: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
    """Emulate LangGraph's ``operator.add`` reducer semantics for local pure-Python testing."""
    merged = dict(state)
    for key, val in update.items():
        if key in ("errors", "warnings", "node_audit_log"):
            merged[key] = list(merged.get(key, [])) + list(val)
        else:
            merged[key] = val
    return merged


def _run_local_graph(state: Dict[str, Any], deps: OrchestratorDependencies) -> Dict[str, Any]:
    """Drive the 8 real nodes using the exact conditional routers exported by ``graph.py``."""
    nodes = make_nodes(deps)
    cur = "emergency_intelligence"
    st = dict(state)
    hops = 0
    while True:
        hops += 1
        if hops > 30:
            raise AssertionError("Workflow loop exceeded safety hop limit.")
        st = _merge_state(st, nodes[cur](st))
        if cur == "emergency_intelligence":
            cur = route_after_emergency_intelligence(st)  # type: ignore[arg-type]
        elif cur == "hospital_intelligence":
            cur = route_after_hospital_intelligence(st)  # type: ignore[arg-type]
        elif cur == "intelligent_dispatch":
            cur = route_after_intelligent_dispatch(st)  # type: ignore[arg-type]
        elif cur == "resource_optimization":
            cur = route_after_resource_optimization(st)  # type: ignore[arg-type]
        elif cur == "resource_conflict_analysis":
            cur = "escalation"
        elif cur == "escalation":
            cur = "human_approval"
        elif cur == "human_approval":
            cur = route_after_human_approval(st, max_reassessments=deps.max_reassessments)  # type: ignore[arg-type]
        elif cur == "final_recommendation":
            return st


class TestOrchestratorPurePython(unittest.TestCase):
    """Comprehensive Phase 6 Step 6.7 verification runnable without DLL-blocked libs."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REPORT_JSON_PATH.is_file():
            raise unittest.SkipTest("hospital_intelligence_report.json missing.")

    def _make_state(self, wf_id: str, reqs: List[Dict[str, Any]], **kw: Any) -> Dict[str, Any]:
        return dict(
            build_initial_workflow_state(
                workflow_id=wf_id,
                optimization_id=f"OPT-{wf_id}",
                raw_requests=reqs,
                report_source_path=str(REPORT_JSON_PATH),
                **kw,
            )
        )

    def test_01_full_happy_path_multiple_patients_and_advisory_ranking(self) -> None:
        captured_payloads: List[Dict[str, Any]] = []

        def fake_interrupt(payload: Dict[str, Any]) -> Dict[str, Any]:
            captured_payloads.append(payload)
            return {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": payload["assignable_emergency_ids"],
                "reviewer_note": "Confirmed capacity across hospitals.",
                "decided_at_utc": (T0 + timedelta(minutes=2)).isoformat(),
            }

        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=fake_interrupt,
            clock_fn=lambda: T0 + timedelta(minutes=2),
        )
        # Note: paused_at_utc=T0 so clock=T0+2m is fresh (<= 15m).
        state = self._make_state(
            "WF-HAPPY-1",
            [
                _pat_dict("EMG-1", "P1", severity="critical"),
                _pat_dict("EMG-2", "P2", severity="high", emergency_category="trauma", required_specialty="trauma_care", requires_icu=False, requires_ventilator=False, required_bed_type="emergency"),
            ],
            as_of_timestamp_utc=T0,
            include_phase4_ranking_context=True,
        )
        state["paused_at_utc"] = T0.isoformat()

        final = _run_local_graph(state, deps)
        report = OrchestratedDispatchReport.model_validate(final["final_recommendation"])

        self.assertEqual(len(captured_payloads), 1)
        self.assertEqual(report.pipeline_status, "APPROVED_FOR_MANUAL_DISPATCH")
        self.assertEqual(report.assigned_count, 2)
        self.assertEqual(report.approved_count, 2)
        self.assertEqual(len(report.per_patient_dispatch_summaries), 2)
        for adv in report.per_patient_dispatch_summaries:
            self.assertTrue(adv.advisory_only)
            self.assertFalse(adv.overrides_cp_sat_result)
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertTrue(report.requires_human_approval)
        self.assertFalse(report.bed_reserved)
        self.assertFalse(report.ambulance_dispatched)
        self.assertFalse(report.forecast_used_as_capacity)
        self.assertFalse(report.llm_used_for_clinical_decisions)
        visited = [e.node_name for e in report.node_audit_log]
        self.assertEqual(
            visited,
            [
                "emergency_intelligence",
                "hospital_intelligence",
                "intelligent_dispatch",
                "resource_optimization",
                "resource_conflict_analysis",
                "escalation",
                "human_approval",
                "final_recommendation",
            ],
        )

    def test_02_invalid_batch_and_duplicate_requests_route_cleanly(self) -> None:
        state = self._make_state(
            "WF-BAD-1",
            [_pat_dict("EMG-X", "P1", confirmed_by_clinician_id="LLM")],
        )
        deps = OrchestratorDependencies(solver_fn=_stub_solver(), clock_fn=lambda: T0)
        final = _run_local_graph(state, deps)
        report = OrchestratedDispatchReport.model_validate(final["final_recommendation"])
        self.assertEqual(report.pipeline_status, "INVALID_BATCH")
        self.assertEqual(report.rejected_request_count, 1)
        self.assertEqual([e.node_name for e in report.node_audit_log], ["emergency_intelligence", "final_recommendation"])

    def test_03_stale_hospital_data_escalates_to_human_without_approval(self) -> None:
        def reject_stale(payload: Dict[str, Any]) -> Dict[str, Any]:
            self.assertEqual(payload["pipeline_status"], "DATA_STALE_ESCALATED")
            self.assertEqual(payload["assignable_emergency_ids"], [])
            return {
                "reviewer_id": "DR-SUP-02",
                "decision": "REJECTED",
                "approved_emergency_ids": [],
                "reviewer_note": "Snapshot outdated; requested fresh pull.",
                "decided_at_utc": (T0 + timedelta(hours=2)).isoformat(),
            }

        state = self._make_state(
            "WF-STALE-1",
            [_pat_dict("EMG-S1", "P1", request_timestamp_utc="2025-06-29T22:00:00Z")],
            as_of_timestamp_utc=T0 + timedelta(hours=2),
        )
        state["paused_at_utc"] = (T0 + timedelta(hours=2)).isoformat()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=reject_stale,
            clock_fn=lambda: T0 + timedelta(hours=2),
        )
        final = _run_local_graph(state, deps)
        report = OrchestratedDispatchReport.model_validate(final["final_recommendation"])
        self.assertEqual(report.pipeline_status, "REJECTED_BY_HUMAN_REVIEWER")
        self.assertEqual(report.assigned_count, 0)
        self.assertTrue(report.escalation_required)
        self.assertIsNone(report.optimization_result)

    def test_04_solver_timeout_and_external_escalation_audit_preserved(self) -> None:
        def escalate(payload: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "reviewer_id": "DR-MEDCTRL-01",
                "decision": "ESCALATED_EXTERNAL",
                "approved_emergency_ids": [],
                "reviewer_note": "Solver timed out; escalated to regional mutual aid.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            }

        state = self._make_state(
            "WF-TO-1",
            [_pat_dict("EMG-T1", "P1", severity="critical")],
            as_of_timestamp_utc=T0,
        )
        state["paused_at_utc"] = T0.isoformat()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(status=OptimizationStatus.SOLVER_TIMEOUT),
            interrupt_fn=escalate,
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        final = _run_local_graph(state, deps)
        report = OrchestratedDispatchReport.model_validate(final["final_recommendation"])
        self.assertEqual(report.pipeline_status, "ESCALATED_EXTERNAL")
        self.assertIsNotNone(report.constraint_report)
        self.assertIsNotNone(report.optimization_result)
        self.assertTrue(report.escalation_required)

    def test_05_stale_pause_resume_triggers_reassessment_loop_with_fresh_retry(self) -> None:
        calls = {"n": 0}

        def interrupt_stale_then_fresh(payload: Dict[str, Any]) -> Dict[str, Any]:
            calls["n"] += 1
            if calls["n"] == 1:
                # Simulate reviewer resuming 30 min late (> 15 min max_approval_pause_minutes)!
                return {
                    "reviewer_id": "DR-SUP-01",
                    "decision": "APPROVED",
                    "approved_emergency_ids": payload["assignable_emergency_ids"],
                    "reviewer_note": "Late approval attempt.",
                    "decided_at_utc": (T0 + timedelta(minutes=30)).isoformat(),
                }
            return {
                "reviewer_id": "DR-SUP-01",
                "decision": "REJECTED",
                "approved_emergency_ids": [],
                "reviewer_note": "Confirmed reassessment cycle completed.",
                "decided_at_utc": (T0 + timedelta(minutes=2)).isoformat(),
            }

        state = self._make_state(
            "WF-REASSESS-1",
            [_pat_dict("EMG-R1", "P1")],
            as_of_timestamp_utc=T0,
            max_approval_pause_minutes=15,
        )
        state["paused_at_utc"] = T0.isoformat()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=interrupt_stale_then_fresh,
            clock_fn=lambda: T0 + timedelta(minutes=2),
            max_reassessments=2,
        )
        final = _run_local_graph(state, deps)
        report = OrchestratedDispatchReport.model_validate(final["final_recommendation"])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(report.reassessment_count, 1)
        self.assertEqual(report.pipeline_status, "REJECTED_BY_HUMAN_REVIEWER")
        self.assertIn("STALE_APPROVAL_BLOCKED:PAUSE_WINDOW_EXCEEDED", report.warnings)

    def test_06_human_approval_blocks_ai_and_invalid_partial_ids(self) -> None:
        state = self._make_state("WF-GUARD-1", [_pat_dict("EMG-G1", "P1")], as_of_timestamp_utc=T0)
        state["paused_at_utc"] = T0.isoformat()

        deps_ai = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=lambda _p: {
                "reviewer_id": "ChatGPT",
                "decision": "APPROVED",
                "approved_emergency_ids": ["EMG-G1"],
                "reviewer_note": "AI cannot approve.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        with self.assertRaises((UnauthorizedReviewerError, ValueError)):
            _run_local_graph(state, deps_ai)

        deps_bad_id = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=lambda _p: {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": ["EMG-UNKNOWN"],
                "reviewer_note": "Wrong ID.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        with self.assertRaises(InvalidHumanApprovalError):
            _run_local_graph(state, deps_bad_id)

    def test_07_checkpoint_serialization_duplicate_guard_and_readonly_output_guard(self) -> None:
        reg = WorkflowExecutionRegistry()
        reg.register("WF-DUP-1")
        with self.assertRaises(DuplicateWorkflowExecutionError):
            reg.register("WF-DUP-1")

        state = self._make_state("WF-SER-1", [_pat_dict("EMG-1", "P1")], as_of_timestamp_utc=T0)
        raw = serialize_workflow_state(state)
        restored = deserialize_workflow_state(raw)
        self.assertEqual(restored["workflow_id"], "WF-SER-1")

        with tempfile.TemporaryDirectory() as tmp:
            cp_path = Path(tmp) / "cp.json"
            save_checkpoint_snapshot(state, cp_path)
            self.assertEqual(load_checkpoint_snapshot(cp_path)["workflow_id"], "WF-SER-1")

            with self.assertRaises(ValueError):
                save_checkpoint_snapshot(state, PROJECT_ROOT / "mediflow_output" / "bad_cp.json")

            # Run a workflow and save/reload OrchestratedDispatchReport
            state["paused_at_utc"] = T0.isoformat()
            deps = OrchestratorDependencies(
                solver_fn=_stub_solver(),
                interrupt_fn=lambda p: {
                    "reviewer_id": "DR-SUP-01",
                    "decision": "PARTIALLY_APPROVED",
                    "approved_emergency_ids": [p["assignable_emergency_ids"][0]],
                    "reviewer_note": "Approved first case.",
                    "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
                },
                clock_fn=lambda: T0 + timedelta(minutes=1),
            )
            state["raw_requests"].append(_pat_dict("EMG-2", "P2"))
            final = _run_local_graph(state, deps)
            rep = OrchestratedDispatchReport.model_validate(final["final_recommendation"])
            out_path = Path(tmp) / "orch_report.json"
            save_orchestrated_report(rep, out_path)
            self.assertEqual(load_orchestrated_report(out_path), rep)

            with self.assertRaises(ValueError):
                save_orchestrated_report(rep, PROJECT_ROOT / "mediflow_output" / "bad_rep.json")


@unittest.skipIf(_LANGGRAPH_ERROR is not None, f"LangGraph unavailable locally: {_LANGGRAPH_ERROR}")
class TestLangGraphCompiled(unittest.TestCase):
    """Compiled LangGraph ``StateGraph`` + ``MemorySaver`` interrupt/resume (Colab/Linux)."""

    def test_08_compiled_graph_interrupt_and_resume_with_memory_saver(self) -> None:
        reg = WorkflowExecutionRegistry()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        compiled = build_mediflow_graph(deps=deps)
        init_state = build_initial_workflow_state(
            workflow_id="WF-LG-1",
            optimization_id="OPT-LG-1",
            raw_requests=[_pat_dict("EMG-1", "P1")],
            report_source_path=str(REPORT_JSON_PATH),
            as_of_timestamp_utc=T0,
        )
        init_state["paused_at_utc"] = T0.isoformat()

        paused = start_workflow(compiled, init_state, registry=reg)
        self.assertIn("__interrupt__", paused)

        resumed = resume_workflow(
            compiled,
            "WF-LG-1",
            {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": ["EMG-1"],
                "reviewer_note": "Approved in compiled LangGraph.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            registry=reg,
        )
        rep = OrchestratedDispatchReport.model_validate(resumed["final_recommendation"])
        self.assertEqual(rep.pipeline_status, "APPROVED_FOR_MANUAL_DISPATCH")
        self.assertFalse(rep.automatic_dispatch_performed)


@unittest.skipIf(
    _LANGGRAPH_ERROR is not None or _ORTOOLS_ERROR is not None,
    f"Requires LangGraph + OR-Tools (Colab/Linux): LG={_LANGGRAPH_ERROR}; ORT={_ORTOOLS_ERROR}",
)
class TestLangGraphWithRealORTools(unittest.TestCase):
    """End-to-end LangGraph + real OR-Tools CP-SAT verification (Google Colab)."""

    def test_09_real_langgraph_and_ortools_multi_patient(self) -> None:
        deps = OrchestratorDependencies(
            solver_fn=_real_solve,
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        compiled = build_mediflow_graph(deps=deps)
        init_state = build_initial_workflow_state(
            workflow_id="WF-LG-ORT-1",
            optimization_id="OPT-LG-ORT-1",
            raw_requests=[
                _pat_dict("EMG-1", "P1", severity="critical"),
                _pat_dict("EMG-2", "P2", severity="high", emergency_category="trauma", required_specialty="trauma_care", requires_icu=False, requires_ventilator=False, required_bed_type="emergency"),
            ],
            report_source_path=str(REPORT_JSON_PATH),
            as_of_timestamp_utc=T0,
        )
        init_state["paused_at_utc"] = T0.isoformat()
        paused = start_workflow(compiled, init_state)
        self.assertIn("__interrupt__", paused)
        resumed = resume_workflow(
            compiled,
            "WF-LG-ORT-1",
            {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": ["EMG-1", "EMG-2"],
                "reviewer_note": "Verified real CP-SAT assignments.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
        )
        rep = OrchestratedDispatchReport.model_validate(resumed["final_recommendation"])
        assert rep.optimization_result is not None
        self.assertTrue(rep.optimization_result.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(rep.optimization_result.constraint_validation_summary.no_over_allocation)
        self.assertFalse(rep.automatic_dispatch_performed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
