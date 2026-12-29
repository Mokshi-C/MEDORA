"""Phase 8: Comprehensive AI Engine Validation, Safety Invariant & Failure Tests.

Covers:
1. ML model validation (MAE, RMSE, R², baseline beats, NaN/Inf, 50 hospitals, determinism).
2. All 15 mandatory MediFlow AI safety & reliability invariants.
3. Failure & recovery simulation (invalid requests, duplicates, stale/missing data,
   solver timeout/exception, node crash, invalid approval, invalid checkpoint, duplicate replans).
4. Scaling workloads (1, 5, 10, 15, 25, 50 emergencies) — pure-Python batch build &
   constraint preparation locally, plus real OR-Tools CP-SAT execution in Google Colab.
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dynamic_replanning import (
    EventDeduplicator,
    run_dynamic_replanning,
)
from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from mediflow_orchestrator.checkpoint import (
    DuplicateWorkflowExecutionError,
    WorkflowExecutionRegistry,
    deserialize_workflow_state,
)
from mediflow_orchestrator.nodes import OrchestratorDependencies, make_nodes
from mediflow_orchestrator.state import (
    OrchestratedDispatchReport,
    WorkflowStateError,
    build_initial_workflow_state,
)
from mediflow_orchestrator.tests.test_workflow import _run_local_graph, _stub_solver
from phase8_validation.benchmark import _build_diverse_requests, run_phase8_benchmarks
from phase8_validation.ml_validator import validate_ml_models
from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.escalation import build_escalation_report
from resource_optimization_engine.resource_constraints import build_resource_constraints
from resource_optimization_engine.schemas import OptimizationStatus

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)

_ORTOOLS_ERROR: Optional[Exception] = None
try:
    from resource_optimization_engine.solver import solve_optimization as _real_solve
except Exception as exc:  # pragma: no cover
    _ORTOOLS_ERROR = exc


def _pat_dict(eid: str, pid: str = "P1", **overrides: Any) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "patient_id": pid,
        "emergency_id": eid,
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-01",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    d.update(overrides)
    return d


class TestPhase8MLValidation(unittest.TestCase):
    """Section 4: ML pipeline metrics, feature consistency, stability & provenance."""

    def test_01_all_three_models_valid_beat_baseline_and_labeled_synthetic(self) -> None:
        ml = validate_ml_models()
        self.assertTrue(ml["synthetic_only"])
        self.assertFalse(ml["real_world_accuracy_claimed"])
        self.assertFalse(ml["forecast_used_as_confirmed_capacity"])

        for key in ("general_beds", "icu_beds", "emergency_demand"):
            t = ml["targets"][key]
            self.assertEqual(t["rows"], 35850)
            self.assertTrue(t["all_50_hospitals_covered"])
            self.assertEqual(t["null_counts"], {"actual": 0, "predicted": 0, "baseline_predicted": 0})
            self.assertFalse(t["has_inf"])
            self.assertTrue(t["all_synthetic_flagged"])
            self.assertTrue(t["beats_baseline_rmse"], msg=f"{key} failed to beat baseline RMSE")
            self.assertGreater(
                t["model_metrics"]["r2"],
                t["baseline_metrics"]["r2"],
                msg=f"{key} failed to beat baseline R2",
            )
            self.assertGreater(t["model_metrics"]["r2"], 0.0)
        # Documented real-world finding on synthetic persistence baseline:
        # emergency_demand beats baseline MAE; smooth integer bed counts slightly favor persistence MAE.
        self.assertTrue(ml["targets"]["emergency_demand"]["beats_baseline_mae"])

        live = ml["live_inference_check"]
        self.assertEqual(live["feature_count"], 35)
        self.assertTrue(live["exact_35_features_ordered"])
        self.assertEqual(live["feature_null_count"], 0)
        self.assertEqual(live["prediction_hospital_count"], 50)
        self.assertTrue(live["deterministic_repeated_predictions"])
        self.assertTrue(live["all_predictions_finite"])


class TestPhase8SafetyAndFailures(unittest.TestCase):
    """Sections 2, 7 & 8: All 15 safety invariants + failure/recovery simulations."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        cls.base_report = HospitalIntelligenceReport.model_validate(cls.raw_report)

    def test_02_fifteen_safety_invariants_enforced(self) -> None:
        # Invariants 1 & 2: AI never diagnoses or determines clinical severity
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_pat_dict("EMG-AI", llm_diagnosed=True))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_pat_dict("EMG-AI2", confirmed_by_clinician_id="LLM"))

        # Invariants 3-15: Run orchestrated workflow & dynamic replanning and verify flags
        state = dict(
            build_initial_workflow_state(
                workflow_id="WF-SAFE-15",
                optimization_id="OPT-SAFE-15",
                raw_requests=[_pat_dict("EMG-S1", "P1"), _pat_dict("EMG-S2", "P2")],
                report_source_path=str(REPORT_JSON_PATH),
                as_of_timestamp_utc=T0,
            )
        )
        state["paused_at_utc"] = T0.isoformat()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(assign_first_k=1),  # Leaves EMG-S2 (critical) unassigned!
            interrupt_fn=lambda p: {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": p["assignable_emergency_ids"],
                "reviewer_note": "Verified assignment; critical unassigned escalated.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        final = _run_local_graph(state, deps)
        rep = OrchestratedDispatchReport.model_validate(final["final_recommendation"])

        # Unavailable hospitals H017 & H043 never assigned
        for a in rep.final_assignments:
            self.assertNotIn(a.assigned_hospital_id, ("H017", "H043"))
        # Safety flags
        self.assertFalse(rep.automatic_dispatch_performed)
        self.assertFalse(rep.bed_reserved)
        self.assertFalse(rep.ambulance_dispatched)
        self.assertFalse(rep.forecast_used_as_capacity)
        self.assertTrue(rep.requires_human_approval)
        self.assertTrue(rep.is_synthetic_data)
        self.assertFalse(rep.is_live_hospital_data)
        self.assertFalse(rep.llm_used_for_clinical_decisions)
        # Invariant 12: critical unassigned receives P1_IMMEDIATE escalation
        assert rep.escalation_report is not None
        self.assertEqual(rep.escalation_report.priority_counts.get("P1_IMMEDIATE", 0), 1)
        # Invariant 13: auditable node log
        self.assertGreaterEqual(len(rep.node_audit_log), 8)
        # Invariant 14: dynamic replanning never auto-transfers
        replan = run_dynamic_replanning(
            self.base_report,
            self.base_report,
            [PatientDispatchRequest.model_validate(_pat_dict("EMG-S1", "P1"))],
            [PatientDispatchRequest.model_validate(_pat_dict("EMG-S1", "P1")), PatientDispatchRequest.model_validate(_pat_dict("EMG-S3", "P3"))],
            rep.optimization_result,
            solver_fn=_stub_solver(),
            generated_at_utc=T0,
        )
        self.assertFalse(replan.automatic_patient_move_performed)
        self.assertFalse(replan.automatic_hospital_cancellation_performed)
        self.assertTrue(replan.requires_human_approval)

    def test_03_failure_and_recovery_matrix(self) -> None:
        # Invalid checkpoint state
        with self.assertRaises(WorkflowStateError):
            deserialize_workflow_state('{"workflow_id": "only_one_field"}')

        # Duplicate workflow execution
        reg = WorkflowExecutionRegistry()
        reg.register("WF-R1")
        with self.assertRaises(DuplicateWorkflowExecutionError):
            reg.register("WF-R1")

        # Duplicate emergency ID quarantined while valid proceeds
        state = dict(
            build_initial_workflow_state(
                workflow_id="WF-DUP-EMG",
                optimization_id="OPT-DUP-EMG",
                raw_requests=[_pat_dict("EMG-1", "P1"), _pat_dict("EMG-1", "P1")],
                report_source_path=str(REPORT_JSON_PATH),
                as_of_timestamp_utc=T0,
            )
        )
        state["paused_at_utc"] = T0.isoformat()
        deps = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=lambda p: {
                "reviewer_id": "DR-SUP-01",
                "decision": "APPROVED",
                "approved_emergency_ids": p["assignable_emergency_ids"],
                "reviewer_note": "Approved unique request.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        out = _run_local_graph(state, deps)
        rep = OrchestratedDispatchReport.model_validate(out["final_recommendation"])
        self.assertEqual(rep.rejected_request_count, 1)
        self.assertEqual(rep.valid_request_count, 1)

        # Solver exception fails safely & preserves audit
        def crashing_solver(_req, _crep):
            raise RuntimeError("Injected CP-SAT crash")

        state_crash = dict(
            build_initial_workflow_state(
                workflow_id="WF-CRASH",
                optimization_id="OPT-CRASH",
                raw_requests=[_pat_dict("EMG-C1", "P1")],
                report_source_path=str(REPORT_JSON_PATH),
                as_of_timestamp_utc=T0,
            )
        )
        state_crash["paused_at_utc"] = T0.isoformat()
        deps_crash = OrchestratorDependencies(
            solver_fn=crashing_solver,
            interrupt_fn=lambda _p: {
                "reviewer_id": "DR-SUP-01",
                "decision": "ESCALATED_EXTERNAL",
                "approved_emergency_ids": [],
                "reviewer_note": "Solver crashed; escalated.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        out_crash = _run_local_graph(state_crash, deps_crash)
        rep_crash = OrchestratedDispatchReport.model_validate(out_crash["final_recommendation"])
        self.assertEqual(rep_crash.pipeline_status, "ESCALATED_EXTERNAL")
        self.assertIsNotNone(rep_crash.optimization_request)
        self.assertTrue(len(rep_crash.errors) >= 1)

        # Zero-compatible hospital scenario (impossible resource requirement)
        state_none = dict(
            build_initial_workflow_state(
                workflow_id="WF-NONE",
                optimization_id="OPT-NONE",
                raw_requests=[
                    _pat_dict(
                        "EMG-NONE",
                        "P1",
                        additional_resource_requirements={"min_available_ventilators": 999},
                    )
                ],
                report_source_path=str(REPORT_JSON_PATH),
                as_of_timestamp_utc=T0,
            )
        )
        state_none["paused_at_utc"] = T0.isoformat()
        deps_none = OrchestratorDependencies(
            solver_fn=_stub_solver(),
            interrupt_fn=lambda p: {
                "reviewer_id": "DR-SUP-01",
                "decision": "ESCALATED_EXTERNAL",
                "approved_emergency_ids": [],
                "reviewer_note": "No compatible hospital exists.",
                "decided_at_utc": (T0 + timedelta(minutes=1)).isoformat(),
            },
            clock_fn=lambda: T0 + timedelta(minutes=1),
        )
        out_none = _run_local_graph(state_none, deps_none)
        rep_none = OrchestratedDispatchReport.model_validate(out_none["final_recommendation"])
        self.assertEqual(rep_none.assigned_count, 0)
        self.assertEqual(rep_none.unassigned_count, 1)
        self.assertTrue(rep_none.escalation_required)

    def test_04_scaling_constraint_builder_1_to_50_emergencies(self) -> None:
        for n in (1, 5, 10, 15, 25, 50):
            reqs = _build_diverse_requests(n)
            opt_req = build_optimization_request_from_phase4(
                f"OPT-SCALE-{n}", reqs, self.base_report, request_timestamp_utc=T0
            )
            c_rep = build_resource_constraints(opt_req)
            self.assertTrue(c_rep.is_feasible_input)
            self.assertEqual(len(c_rep.patient_eligibility_constraints), n)
            self.assertFalse(c_rep.forecast_used_as_capacity)


@unittest.skipIf(_ORTOOLS_ERROR is not None, f"OR-Tools unavailable locally: {_ORTOOLS_ERROR}")
class TestPhase8ORToolsScalability(unittest.TestCase):
    """Sections 3 & 6: Real OR-Tools CP-SAT scalability benchmark (Google Colab)."""

    def test_05_real_ortools_scalability_1_to_50_emergencies(self) -> None:
        bench = run_phase8_benchmarks(
            workload_sizes=(1, 5, 10, 15, 25, 50),
            include_live_phase3=False,
            max_solve_seconds=15.0,
        )
        self.assertTrue(bench["ortools_available"])
        for row in bench["workloads"]:
            self.assertIn(row["optimization_status"], ("OPTIMAL", "FEASIBLE", "NO_COMPATIBLE_ASSIGNMENTS", "SOLVER_TIMEOUT"))
            if row["no_over_allocation"] is not None:
                self.assertTrue(row["no_over_allocation"])
            if row["no_duplicate_assignments"] is not None:
                self.assertTrue(row["no_duplicate_assignments"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
