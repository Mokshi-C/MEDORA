"""Phase 7 Step 7.7: Dynamic Replanning Test Suite.

Covers all 11 required operational change scenarios plus Step 7.5 safety
invariants, Step 7.6 LangGraph integration bridge / loop cap, JSON persistence
guard, and an optional real OR-Tools integration test for Google Colab.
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

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.escalation import build_escalation_report
from resource_optimization_engine.resource_constraints import RESOURCE_NAMES, build_resource_constraints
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

from dynamic_replanning import (
    AssignmentChangeType,
    EventDeduplicator,
    ReplanningEventType,
    load_replanning_result,
    make_replanning_node,
    run_dynamic_replanning,
    save_replanning_result,
    should_trigger_replanning,
)

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)

_ORTOOLS_ERROR: Optional[Exception] = None
try:
    from resource_optimization_engine.solver import solve_optimization as _real_solve
except Exception as exc:  # pragma: no cover
    _ORTOOLS_ERROR = exc


def _pat(eid: str, pid: str = "P1", **overrides: Any) -> PatientDispatchRequest:
    data: Dict[str, Any] = {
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
    data.update(overrides)
    return PatientDispatchRequest.model_validate(data)


def _mutate_report(
    base_raw: Dict[str, Any],
    hospital_id: str,
    obs_updates: Optional[Dict[str, Any]] = None,
    operating_status: Optional[str] = None,
    dispatch_eligible: Optional[bool] = None,
    as_of_utc: Optional[datetime] = None,
) -> HospitalIntelligenceReport:
    raw = copy.deepcopy(base_raw)
    if as_of_utc is not None:
        iso = as_of_utc.isoformat()
        raw["as_of_timestamp_utc"] = iso
        raw["generated_at_utc"] = iso
    for h in raw["hospitals"]:
        if as_of_utc is not None:
            h["observed_dispatchable_resources"]["resource_timestamp_utc"] = as_of_utc.isoformat()
        if h["profile"]["hospital_id"] == hospital_id:
            if obs_updates:
                for k, v in obs_updates.items():
                    h["observed_dispatchable_resources"][k] = v
            if operating_status is not None:
                h["dispatch_assessment"]["operating_status"] = operating_status
                if operating_status == "Completely Unavailable":
                    h["dispatch_assessment"]["dispatch_eligible"] = False
                    h["dispatch_assessment"]["dispatch_status"] = "EXCLUDED_UNAVAILABLE"
                    h["dispatch_assessment"]["dispatch_capacity_factor"] = 0.0
                    h["dispatch_assessment"]["exclusion_reasons"] = ["OPERATING_STATUS_COMPLETELY_UNAVAILABLE"]
                    for zero_key in (
                        "available_general_beds",
                        "available_icu_beds",
                        "available_emergency_beds",
                        "available_ventilators",
                        "cardiologists_on_duty",
                        "neurologists_on_duty",
                        "orthopaedic_specialists_on_duty",
                        "trauma_specialists_on_duty",
                        "emergency_doctors_on_duty",
                        "nurses_on_duty",
                        "emergency_teams_available",
                    ):
                        h["observed_dispatchable_resources"][zero_key] = 0
                    if hospital_id in raw["summary"]["eligible_hospital_ids"]:
                        raw["summary"]["eligible_hospital_ids"].remove(hospital_id)
                        raw["summary"]["eligible_count"] = len(raw["summary"]["eligible_hospital_ids"])
                    if hospital_id not in raw["summary"]["unavailable_hospital_ids"]:
                        raw["summary"]["unavailable_hospital_ids"].append(hospital_id)
                        raw["summary"]["completely_unavailable_count"] = len(raw["summary"]["unavailable_hospital_ids"])
                    if hospital_id not in raw["summary"]["excluded_hospital_ids"]:
                        raw["summary"]["excluded_hospital_ids"].append(hospital_id)
                        raw["summary"]["excluded_count"] = len(raw["summary"]["excluded_hospital_ids"])
            if dispatch_eligible is not None:
                h["dispatch_assessment"]["dispatch_eligible"] = dispatch_eligible
    return HospitalIntelligenceReport.model_validate(raw)


def _greedy_solver(pick_index: int = 0):
    def _solve(req: OptimizationRequest, c_report) -> OptimizationResult:
        p_map = {p.emergency_id: p for p in req.patients}
        h_map = {h.hospital_id: h for h in req.hospitals}
        alloc = {h.hospital_id: {r: 0 for r in RESOURCE_NAMES} for h in c_report.hospital_capacity_constraints}
        counts = {h.hospital_id: 0 for h in c_report.hospital_capacity_constraints}
        assignments: List[PatientAssignment] = []
        unassigned: List[UnassignedPatient] = []

        for p_el in c_report.patient_eligibility_constraints:
            pat = p_map[p_el.emergency_id]
            eligible = []
            for hid in p_el.feasible_hospital_ids:
                hc = next(x for x in c_report.hospital_capacity_constraints if x.hospital_id == hid)
                if all(alloc[hid][r] + p_el.resource_demands[r] <= hc.capacities[r] for r in RESOURCE_NAMES):
                    eligible.append(hid)
            chosen = eligible[min(pick_index, len(eligible) - 1)] if eligible else None
            if chosen is not None:
                tc = next(t for t in pat.hospital_travel_costs if t.hospital_id == chosen)
                counts[chosen] += 1
                for r in RESOURCE_NAMES:
                    alloc[chosen][r] += p_el.resource_demands[r]
                assignments.append(
                    PatientAssignment(
                        patient_id=pat.patient_id,
                        emergency_id=pat.emergency_id,
                        assigned_hospital_id=chosen,
                        operating_status=h_map[chosen].operating_status,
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
                        reasons=["NO_CAPACITY"],
                    )
                )

        def ru(a: int, u: int) -> ResourceUtilization:
            return ResourceUtilization(available=a, allocated=u, remaining=a - u, utilization_ratio=round(u / a, 4) if a else 0.0)

        util = [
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
        return OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=OptimizationStatus.OPTIMAL if assignments else OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS,
            solver_status=SolverStatus.OPTIMAL if assignments else SolverStatus.NOT_RUN,
            objective_value=round(sum(a.travel_cost for a in assignments), 4),
            patient_assignments=assignments,
            unassigned_patients=unassigned,
            hospital_resource_utilization=util,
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


class TestDynamicReplanningPurePython(unittest.TestCase):
    """Covers all 11 required Step 7.7 scenarios + Step 7.5/7.6 guards locally."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REPORT_JSON_PATH.is_file():
            raise unittest.SkipTest("hospital_intelligence_report.json missing.")
        cls.base_raw = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        cls.base_report = HospitalIntelligenceReport.model_validate(cls.base_raw)
        cls.p1 = _pat("EMG-1", "P1")
        req = build_optimization_request_from_phase4("OPT-BASE", [cls.p1], cls.base_report, request_timestamp_utc=T0)
        c_rep = build_resource_constraints(req)
        cls.base_res = _greedy_solver(0)(req, c_rep)
        cls.base_conflict = analyze_resource_conflicts(req, c_rep, cls.base_res)
        cls.base_esc = build_escalation_report(req, c_rep, cls.base_res, cls.base_conflict, generated_at_utc=T0)
        cls.target_hid = cls.base_res.patient_assignments[0].assigned_hospital_id

    def test_01_hospital_loses_general_beds(self) -> None:
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"available_general_beds": 0})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        self.assertEqual(res.status, "REOPTIMIZED_PENDING_HUMAN_APPROVAL")
        assert res.reassessment is not None
        self.assertIn(ReplanningEventType.GENERAL_BEDS_CHANGED, res.reassessment.diff.detected_event_types)
        self.assertTrue(res.reassessment.diff.has_capacity_reduction)
        self.assertFalse(res.automatic_patient_move_performed)
        self.assertTrue(res.requires_human_approval)

    def test_02_icu_availability_decreases(self) -> None:
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"available_icu_beds": 0})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None
        self.assertIn(ReplanningEventType.ICU_CAPACITY_CHANGED, res.reassessment.diff.detected_event_types)
        self.assertIn("EMG-1", res.reassessment.invalidated_emergency_ids)
        self.assertIn("INSUFFICIENT_ICU_BEDS", res.reassessment.invalidation_reasons["EMG-1"])

    def test_03_ventilator_becomes_unavailable(self) -> None:
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"available_ventilators": 0})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None
        self.assertIn(ReplanningEventType.VENTILATOR_AVAILABILITY_CHANGED, res.reassessment.diff.detected_event_types)
        self.assertIn("INSUFFICIENT_VENTILATORS", res.reassessment.invalidation_reasons["EMG-1"])

    def test_04_specialist_becomes_unavailable(self) -> None:
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"cardiologists_on_duty": 0})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None
        self.assertIn(ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED, res.reassessment.diff.detected_event_types)
        self.assertIn("SPECIALIST_UNAVAILABLE:cardiologists_on_duty", res.reassessment.invalidation_reasons["EMG-1"])

    def test_05_hospital_becomes_completely_unavailable(self) -> None:
        upd = _mutate_report(self.base_raw, self.target_hid, operating_status="Completely Unavailable")
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        self.assertEqual(res.status, "REOPTIMIZED_PENDING_HUMAN_APPROVAL")
        assert res.reassessment is not None and res.change_report is not None
        self.assertIn(self.target_hid, res.reassessment.diff.newly_unavailable_hospitals)
        self.assertEqual(len(res.change_report.changed_assignments), 1)
        chg = res.change_report.changed_assignments[0]
        self.assertEqual(chg.change_type, AssignmentChangeType.CHANGED_HOSPITAL)
        self.assertNotEqual(chg.updated_hospital_id, self.target_hid)
        self.assertFalse(res.automatic_hospital_cancellation_performed)

    def test_06_hospital_capacity_increases(self) -> None:
        other_hid = next(h.profile.hospital_id for h in self.base_report.hospitals if h.profile.hospital_id != self.target_hid)
        orig_val = next(h.observed_dispatchable_resources.available_icu_beds for h in self.base_report.hospitals if h.profile.hospital_id == other_hid)
        upd = _mutate_report(self.base_raw, other_hid, obs_updates={"available_icu_beds": int(orig_val or 0) + 5})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None
        self.assertTrue(res.reassessment.diff.has_capacity_increase)
        self.assertEqual(res.status, "REOPTIMIZED_PENDING_HUMAN_APPROVAL")

    def test_07_new_emergency_arrives(self) -> None:
        p2 = _pat("EMG-2", "P2", clinician_confirmed_severity="high")
        res = run_dynamic_replanning(
            self.base_report, self.base_report, [self.p1], [self.p1, p2], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None and res.change_report is not None
        self.assertEqual(res.reassessment.diff.newly_registered_emergency_ids, ["EMG-2"])
        self.assertEqual([c.emergency_id for c in res.change_report.newly_assigned_emergencies], ["EMG-2"])

    def test_08_existing_recommendation_becomes_stale(self) -> None:
        res = run_dynamic_replanning(
            self.base_report, self.base_report, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            reference_timestamp_utc=T0 + timedelta(hours=2),
            max_report_age_minutes=10,
            solver_fn=_greedy_solver(0),
            generated_at_utc=T0 + timedelta(hours=2),
        )
        self.assertEqual(res.status, "STALE_DATA_REJECTED")
        assert res.reassessment is not None
        self.assertTrue(res.reassessment.diff.stale_data_detected)
        self.assertIsNone(res.updated_optimization_result)

    def test_09_multiple_changes_arrive_together(self) -> None:
        p2 = _pat("EMG-2", "P2", clinician_confirmed_severity="moderate")
        upd = _mutate_report(
            self.base_raw,
            self.target_hid,
            obs_updates={
                "available_icu_beds": 0,
                "available_ventilators": 0,
                "cardiologists_on_duty": 0,
            },
        )
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1, p2], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        assert res.reassessment is not None
        etypes = set(res.reassessment.diff.detected_event_types)
        self.assertTrue(
            {
                ReplanningEventType.ICU_CAPACITY_CHANGED,
                ReplanningEventType.VENTILATOR_AVAILABILITY_CHANGED,
                ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED,
                ReplanningEventType.NEW_EMERGENCY_REGISTERED,
            }.issubset(etypes)
        )

    def test_10_duplicate_update_event_ignored_and_idempotent(self) -> None:
        dedup = EventDeduplicator()
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"available_icu_beds": 0})
        first = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            deduplicator=dedup, solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        second = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            deduplicator=dedup, solver_fn=_greedy_solver(0), generated_at_utc=T0,
        )
        self.assertEqual(first.status, "REOPTIMIZED_PENDING_HUMAN_APPROVAL")
        self.assertEqual(second.status, "DUPLICATE_EVENT_IGNORED")
        self.assertTrue(len(second.duplicate_event_ids) >= 1)

    def test_11_solver_returns_different_assignment_and_safety_flags(self) -> None:
        # Force solver to pick the second eligible hospital -> CHANGED_HOSPITAL explained!
        upd = _mutate_report(self.base_raw, self.target_hid, obs_updates={"available_general_beds": 0})
        res = run_dynamic_replanning(
            self.base_report, upd, [self.p1], [self.p1], self.base_res, self.base_conflict, self.base_esc,
            solver_fn=_greedy_solver(pick_index=1), generated_at_utc=T0,
        )
        assert res.change_report is not None
        self.assertEqual(len(res.change_report.changed_assignments), 1)
        chg = res.change_report.changed_assignments[0]
        self.assertEqual(chg.previous_hospital_id, self.target_hid)
        self.assertNotEqual(chg.updated_hospital_id, self.target_hid)
        self.assertFalse(res.change_report.llm_overrode_solver)
        self.assertFalse(res.automatic_patient_move_performed)
        self.assertFalse(res.automatic_bed_reservation_performed)
        self.assertFalse(res.automatic_ambulance_dispatch_performed)
        self.assertFalse(res.automatic_hospital_cancellation_performed)
        self.assertTrue(res.requires_human_approval)

    def test_12_langgraph_integration_bridge_loop_cap_and_persistence_guard(self) -> None:
        self.assertEqual(should_trigger_replanning({"reassessment_required": True, "reassessment_count": 0}, max_replanning_cycles=2), "dynamic_replan")
        self.assertEqual(should_trigger_replanning({"reassessment_required": True, "reassessment_count": 3}, max_replanning_cycles=2), "final_recommendation")

        node = make_replanning_node(solver_fn=_greedy_solver(0), max_replanning_cycles=2)
        upd = _mutate_report(self.base_raw, self.target_hid, operating_status="Completely Unavailable")
        state = {
            "workflow_id": "WF-7",
            "optimization_id": "OPT-7",
            "hospital_intelligence_report": self.base_report.model_dump(mode="json"),
            "updated_hospital_intelligence_report": upd.model_dump(mode="json"),
            "validated_requests": [self.p1.model_dump(mode="json")],
            "optimization_result": self.base_res.model_dump(mode="json"),
            "conflict_report": self.base_conflict.model_dump(mode="json"),
            "escalation_report": self.base_esc.model_dump(mode="json"),
            "reassessment_count": 0,
            "max_report_age_minutes": 0,
            "max_resource_staleness_minutes": 0,
        }
        out = node(state)
        self.assertEqual(out["pipeline_status"], "AWAITING_HUMAN_APPROVAL")
        self.assertTrue(out["human_approval_required"])
        self.assertEqual(out["reassessment_count"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            from dynamic_replanning.schemas import ReplanningResult
            rr = ReplanningResult.model_validate(out["replanning_result"])
            saved = save_replanning_result(rr, Path(tmp) / "replan.json")
            self.assertEqual(load_replanning_result(saved), rr)
            with self.assertRaises(ValueError):
                save_replanning_result(rr, PROJECT_ROOT / "mediflow_output" / "bad_replan.json")


@unittest.skipIf(_ORTOOLS_ERROR is not None, f"OR-Tools unavailable locally: {_ORTOOLS_ERROR}")
class TestDynamicReplanningORTools(unittest.TestCase):
    """Real OR-Tools CP-SAT dynamic replanning test (executed in Google Colab)."""

    def test_13_real_ortools_reoptimization_after_hospital_closure(self) -> None:
        base_raw = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        base_report = HospitalIntelligenceReport.model_validate(base_raw)
        p1 = _pat("EMG-R1", "P1")
        req = build_optimization_request_from_phase4("OPT-R1", [p1], base_report, request_timestamp_utc=T0)
        c_rep = build_resource_constraints(req)
        prev_res = _real_solve(req, constraint_report=c_rep)
        closed_hid = prev_res.patient_assignments[0].assigned_hospital_id

        upd = _mutate_report(base_raw, closed_hid, operating_status="Completely Unavailable")
        replan = run_dynamic_replanning(
            base_report, upd, [p1], [p1], prev_res, solver_fn=_real_solve, generated_at_utc=T0
        )
        self.assertEqual(replan.status, "REOPTIMIZED_PENDING_HUMAN_APPROVAL")
        assert replan.updated_optimization_result is not None
        self.assertTrue(replan.updated_optimization_result.constraint_validation_summary.all_constraints_satisfied)
        self.assertNotEqual(
            replan.updated_optimization_result.patient_assignments[0].assigned_hospital_id,
            closed_hid,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
