"""Phase 5 Step 5.5 tests: Resource Conflict Handling.

Tests are cleanly split into two groups:
1. ``TestConflictHandlerPurePython`` — Zero OR-Tools dependency; executes locally
   even where Windows Application Control blocks OR-Tools native DLLs.
2. ``TestResourceConflictsORTools`` — End-to-end CP-SAT conflict tests; skipped
   automatically if OR-Tools cannot be imported locally and run in full in Colab.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.resource_constraints import build_resource_constraints
from resource_optimization_engine.schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    SolverStatus,
    UnassignedPatient,
)

# Check OR-Tools availability without breaking pure-Python analyzer tests!
_ORTOOLS_ERROR = None
try:
    from resource_optimization_engine.solver import solve_optimization
except Exception as exc:  # pragma: no cover - triggered under Windows App Control
    _ORTOOLS_ERROR = exc


def _hosp(hid: str, **overrides):
    data = {
        "hospital_id": hid,
        "operating_status": "Operational",
        "available_general_beds": 5,
        "available_icu_beds": 2,
        "available_emergency_beds": 3,
        "available_ventilators": 2,
        "available_doctors": 5,
        "available_nurses": 10,
        "available_emergency_teams": 3,
        "available_specialists": {
            "cardiologists_on_duty": 2,
            "neurologists_on_duty": 2,
            "orthopaedic_specialists_on_duty": 2,
            "trauma_specialists_on_duty": 2,
        },
        "dispatch_capacity_factor": 1.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _limited_hosp(hid: str, **overrides):
    data = {
        "operating_status": "Temporarily Limited",
        "dispatch_capacity_factor": 0.5,
        "available_general_beds": 2,
        "available_icu_beds": 1,
        "available_emergency_beds": 1,
        "available_ventilators": 1,
    }
    data.update(overrides)
    return _hosp(hid, **data)


def _unavail_hosp(hid: str = "H017"):
    return {
        "hospital_id": hid,
        "operating_status": "Completely Unavailable",
        "available_general_beds": 0,
        "available_icu_beds": 0,
        "available_emergency_beds": 0,
        "available_ventilators": 0,
        "available_doctors": 0,
        "available_nurses": 0,
        "available_emergency_teams": 0,
        "available_specialists": {},
        "dispatch_capacity_factor": 0.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }


def _pat(eid: str, pid: str, compatible: list[str], costs: dict[str, float], **overrides):
    data = {
        "patient_id": pid,
        "emergency_id": eid,
        "clinician_confirmed_severity": "moderate",
        "confirmed_by_clinician_id": "DR-01",
        "required_specialty": "cardiology",
        "required_bed_type": "icu",
        "requires_icu": True,
        "requires_ventilator": False,
        "compatible_hospital_ids": compatible,
        "hospital_travel_costs": [
            {"hospital_id": hid, "distance_km": float(costs[hid]), "travel_cost": float(costs[hid])}
            for hid in compatible
        ],
    }
    data.update(overrides)
    return data


def _req(patients, hospitals, **overrides):
    data = {
        "optimization_id": "OPT-STEP55-001",
        "patients": patients,
        "hospitals": hospitals,
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_optimization_time_seconds": 5.0,
    }
    data.update(overrides)
    return OptimizationRequest.model_validate(data)


def _ru(avail: int, alloc: int) -> dict:
    rem = avail - alloc
    return {
        "available": avail,
        "allocated": alloc,
        "remaining": rem,
        "utilization_ratio": round(alloc / avail, 4) if avail > 0 else 0.0,
    }


class TestConflictHandlerPurePython(unittest.TestCase):
    """Pure-Python conflict analyzer tests (no OR-Tools native DLLs required)."""

    def test_01_exact_bottleneck_attribution_and_zero_capacity_distinguished_from_exhausted(self) -> None:
        # H1 has 1 vent (EXHAUSTED after EMG-1) and 0 neurologists (UNAVAILABLE, NOT exhausted!).
        req = _req(
            [
                _pat("EMG-1", "P1", ["H1"], {"H1": 3.0}, requires_ventilator=True, clinician_confirmed_severity="critical"),
                _pat("EMG-2", "P2", ["H1"], {"H1": 4.0}, requires_ventilator=True, clinician_confirmed_severity="critical"),
            ],
            [
                _hosp(
                    "H1",
                    available_icu_beds=3,
                    available_ventilators=1,
                    available_specialists={"cardiologists_on_duty": 2, "neurologists_on_duty": 0, "orthopaedic_specialists_on_duty": 0, "trauma_specialists_on_duty": 0},
                )
            ],
        )
        c_rep = build_resource_constraints(req)
        result = OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=OptimizationStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
            objective_value=3.0,
            patient_assignments=[
                PatientAssignment(
                    patient_id="P1",
                    emergency_id="EMG-1",
                    assigned_hospital_id="H1",
                    operating_status="Operational",
                    required_bed_type="icu",
                    uses_icu=True,
                    uses_ventilator=True,
                    distance_km=3.0,
                    travel_cost=3.0,
                )
            ],
            unassigned_patients=[
                UnassignedPatient(
                    patient_id="P2",
                    emergency_id="EMG-2",
                    clinician_confirmed_severity="critical",
                    reasons=["UNASSIGNED_DUE_TO_SHARED_RESOURCE_CAPACITY_CONSTRAINTS"],
                )
            ],
            hospital_resource_utilization=[
                HospitalResourceUtilization(
                    hospital_id="H1",
                    operating_status="Operational",
                    assigned_patient_count=1,
                    general_beds=_ru(5, 0),
                    icu_beds=_ru(3, 1),
                    emergency_beds=_ru(3, 0),
                    ventilators=_ru(1, 1),
                    doctors=_ru(5, 0),
                    nurses=_ru(10, 0),
                    emergency_teams=_ru(3, 0),
                    cardiologists=_ru(2, 1),
                    neurologists=_ru(0, 0),
                    orthopaedic_specialists=_ru(0, 0),
                    trauma_specialists=_ru(0, 0),
                )
            ],
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc="2025-06-29T20:00:01Z",
        )
        conflict = analyze_resource_conflicts(req, c_rep, result)

        # Zero-capacity specialists MUST be UNAVAILABLE, NEVER EXHAUSTED!
        self.assertEqual(conflict.exhausted_resources_by_hospital["H1"], ["ventilators"])
        self.assertIn("neurologists_on_duty", conflict.unavailable_resources_by_hospital["H1"])
        self.assertNotIn("neurologists_on_duty", conflict.exhausted_resources_by_hospital["H1"])

        # Contested ventilator summary tracks winner vs displaced accurately.
        vent_c = next(c for c in conflict.contested_resources if c.resource_name == "ventilators")
        self.assertEqual(vent_c.capacity, 1)
        self.assertEqual(vent_c.allocated, 1)
        self.assertEqual(vent_c.remaining, 0)
        self.assertTrue(vent_c.is_exhausted)
        self.assertEqual(vent_c.assigned_emergency_ids, ["EMG-1"])
        self.assertEqual(vent_c.displaced_emergency_ids, ["EMG-2"])

        # Exact bottleneck attribution for EMG-2 + critical escalation!
        u2 = conflict.unassigned_conflict_details[0]
        self.assertEqual(u2.attribution_status, "ATTRIBUTED")
        self.assertEqual(u2.bottlenecks[0].resource_name, "ventilators")
        self.assertEqual(u2.bottlenecks[0].resource_state, "EXHAUSTED")
        self.assertEqual(conflict.escalation_summary.unassigned_critical_count, 1)
        self.assertTrue(conflict.escalation_summary.escalation_required)
        self.assertTrue(any("IMMEDIATE_ESCALATION" in a for a in conflict.escalation_summary.recommended_actions))

        # Safety invariants + deterministic JSON
        self.assertFalse(conflict.automatic_dispatch_performed)
        self.assertTrue(conflict.requires_human_approval)
        self.assertFalse(conflict.forecast_used_as_capacity)
        conflict2 = analyze_resource_conflicts(req, c_rep, result)
        self.assertEqual(conflict, conflict2)
        json.dumps(conflict.model_dump(mode="json"))

    def test_02_restricted_hospital_summary_and_unknown_incomplete_data(self) -> None:
        req = _req(
            [
                _pat("EMG-R1", "P1", ["H006"], {"H006": 5.0}),
                _pat("EMG-U1", "P2", ["H006"], {"H006": 6.0}, clinician_confirmed_severity="high"),
            ],
            [_limited_hosp("H006", available_icu_beds=1)],
        )
        c_rep = build_resource_constraints(req)
        # Intentionally omit hospital_resource_utilization to simulate incomplete/unknown data!
        result = OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=OptimizationStatus.FEASIBLE,
            solver_status=SolverStatus.FEASIBLE,
            objective_value=5.0,
            patient_assignments=[
                PatientAssignment(
                    patient_id="P1",
                    emergency_id="EMG-R1",
                    assigned_hospital_id="H006",
                    operating_status="Temporarily Limited",
                    required_bed_type="icu",
                    uses_icu=True,
                    uses_ventilator=False,
                    distance_km=5.0,
                    travel_cost=5.0,
                )
            ],
            unassigned_patients=[
                UnassignedPatient(
                    patient_id="P2",
                    emergency_id="EMG-U1",
                    clinician_confirmed_severity="high",
                    reasons=["UNKNOWN"],
                )
            ],
            hospital_resource_utilization=[],  # Incomplete!
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc="2025-06-29T20:00:01Z",
        )
        conflict = analyze_resource_conflicts(req, c_rep, result)
        # Must report UNKNOWN instead of guessing bottlenecks!
        self.assertEqual(conflict.unassigned_conflict_details[0].attribution_status, "UNKNOWN")
        self.assertIn("UNKNOWN", conflict.unassigned_conflict_details[0].summary_reason_codes)
        # Restricted hospital assignment summary present.
        self.assertEqual(len(conflict.restricted_hospital_assignments), 1)
        self.assertEqual(conflict.restricted_hospital_assignments[0].hospital_id, "H006")
        self.assertEqual(conflict.restricted_hospital_assignments[0].dispatch_capacity_factor, 0.5)
        self.assertTrue(conflict.escalation_summary.escalation_required)
        self.assertEqual(conflict.escalation_summary.unassigned_high_count, 1)


@unittest.skipIf(_ORTOOLS_ERROR is not None, f"OR-Tools unavailable locally: {_ORTOOLS_ERROR}")
class TestResourceConflictsORTools(unittest.TestCase):
    """End-to-end CP-SAT conflict & Stage-4 tie-break tests (executed in Google Colab)."""

    def test_03_emergency_teams_only_bottleneck(self) -> None:
        # Plenty of beds/doctors/nurses, ONLY 1 emergency team!
        req = _req(
            [
                _pat("EMG-T1", "P1", ["H1"], {"H1": 5.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="critical", additional_resource_requirements={"requires_emergency_team": True}),
                _pat("EMG-T2", "P2", ["H1"], {"H1": 2.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="low", additional_resource_requirements={"requires_emergency_team": True}),
            ],
            [_hosp("H1", available_emergency_beds=5, available_doctors=5, available_nurses=10, available_emergency_teams=1)],
        )
        c_rep = build_resource_constraints(req)
        res = solve_optimization(req, constraint_report=c_rep)
        conflict = analyze_resource_conflicts(req, c_rep, res)

        self.assertEqual([a.emergency_id for a in res.patient_assignments], ["EMG-T1"])
        self.assertEqual(conflict.exhausted_resources_by_hospital["H1"], ["emergency_teams"])
        self.assertEqual(conflict.unassigned_conflict_details[0].bottlenecks[0].resource_name, "emergency_teams")

    def test_04_neurology_orthopaedic_and_trauma_specialist_contention(self) -> None:
        req = _req(
            [
                _pat("EMG-N1", "P1", ["H1"], {"H1": 5.0}, required_specialty="neurology", required_bed_type="icu", requires_icu=True, clinician_confirmed_severity="critical"),
                _pat("EMG-N2", "P2", ["H1"], {"H1": 2.0}, required_specialty="neurology", required_bed_type="icu", requires_icu=True, clinician_confirmed_severity="low"),
                _pat("EMG-O1", "P3", ["H1"], {"H1": 5.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False, clinician_confirmed_severity="high"),
                _pat("EMG-O2", "P4", ["H1"], {"H1": 2.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False, clinician_confirmed_severity="moderate"),
                _pat("EMG-TR1", "P5", ["H1"], {"H1": 5.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="critical"),
                _pat("EMG-TR2", "P6", ["H1"], {"H1": 2.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="low"),
            ],
            [
                _hosp(
                    "H1",
                    available_general_beds=5,
                    available_icu_beds=5,
                    available_emergency_beds=5,
                    available_specialists={
                        "cardiologists_on_duty": 0,
                        "neurologists_on_duty": 1,
                        "orthopaedic_specialists_on_duty": 1,
                        "trauma_specialists_on_duty": 1,
                    },
                )
            ],
        )
        c_rep = build_resource_constraints(req)
        res = solve_optimization(req, constraint_report=c_rep)
        conflict = analyze_resource_conflicts(req, c_rep, res)

        self.assertEqual(
            sorted(a.emergency_id for a in res.patient_assignments),
            ["EMG-N1", "EMG-O1", "EMG-TR1"],
        )
        self.assertEqual(
            set(conflict.exhausted_resources_by_hospital["H1"]),
            {"neurologists_on_duty", "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty"},
        )
        self.assertNotIn("cardiologists_on_duty", conflict.exhausted_resources_by_hospital["H1"])
        self.assertIn("cardiologists_on_duty", conflict.unavailable_resources_by_hospital["H1"])

    def test_05_total_exhaustion_across_multiple_hospitals_and_critical_escalation(self) -> None:
        req = _req(
            [
                _pat("EMG-1", "P1", ["H1", "H2"], {"H1": 2.0, "H2": 3.0}, clinician_confirmed_severity="critical"),
                _pat("EMG-2", "P2", ["H1", "H2"], {"H1": 3.0, "H2": 2.0}, clinician_confirmed_severity="critical"),
                _pat("EMG-3", "P3", ["H1", "H2"], {"H1": 1.0, "H2": 1.0}, clinician_confirmed_severity="critical"),
            ],
            [_hosp("H1", available_icu_beds=1), _hosp("H2", available_icu_beds=1)],
        )
        c_rep = build_resource_constraints(req)
        res = solve_optimization(req, constraint_report=c_rep)
        conflict = analyze_resource_conflicts(req, c_rep, res)

        self.assertEqual(len(res.patient_assignments), 2)
        self.assertEqual(len(res.unassigned_patients), 1)
        self.assertEqual(conflict.escalation_summary.unassigned_critical_count, 1)
        self.assertTrue(conflict.escalation_summary.escalation_required)
        self.assertIn("icu_beds", conflict.exhausted_resources_by_hospital["H1"])
        self.assertIn("icu_beds", conflict.exhausted_resources_by_hospital["H2"])

    def test_06_equal_severity_conflict_with_three_patients(self) -> None:
        # All 3 have equal severity (high); H1 has 2 ICU beds -> 2 closest win (costs 2 + 4 = 6).
        req = _req(
            [
                _pat("EMG-1", "P1", ["H1"], {"H1": 12.0}, clinician_confirmed_severity="high"),
                _pat("EMG-2", "P2", ["H1"], {"H1": 2.0}, clinician_confirmed_severity="high"),
                _pat("EMG-3", "P3", ["H1"], {"H1": 4.0}, clinician_confirmed_severity="high"),
            ],
            [_hosp("H1", available_icu_beds=2)],
        )
        c_rep = build_resource_constraints(req)
        res = solve_optimization(req, constraint_report=c_rep)
        self.assertEqual(sorted(a.emergency_id for a in res.patient_assignments), ["EMG-2", "EMG-3"])
        self.assertEqual(res.objective_value, 6.0)
        self.assertEqual([u.emergency_id for u in res.unassigned_patients], ["EMG-1"])

    def test_07_operational_preferred_over_temporarily_limited_on_exact_tie_only(self) -> None:
        # Exact tie on count, severity, and travel cost (10.0) -> Stage 4 MUST pick Operational H_OP!
        req_tie = _req(
            [_pat("EMG-1", "P1", ["H_LIM", "H_OP"], {"H_LIM": 10.0, "H_OP": 10.0})],
            [_limited_hosp("H_LIM"), _hosp("H_OP"), _unavail_hosp("H_UN")],
        )
        res_tie = solve_optimization(req_tie)
        self.assertEqual(res_tie.patient_assignments[0].assigned_hospital_id, "H_OP")

        # When Temporarily Limited is strictly closer (5.0 vs 10.0), Stage 3 travel cost MUST win!
        req_cheaper = _req(
            [_pat("EMG-1", "P1", ["H_LIM", "H_OP"], {"H_LIM": 5.0, "H_OP": 10.0})],
            [_limited_hosp("H_LIM"), _hosp("H_OP"), _unavail_hosp("H_UN")],
        )
        c_rep = build_resource_constraints(req_cheaper)
        res_cheaper = solve_optimization(req_cheaper, constraint_report=c_rep)
        conflict = analyze_resource_conflicts(req_cheaper, c_rep, res_cheaper)
        self.assertEqual(res_cheaper.patient_assignments[0].assigned_hospital_id, "H_LIM")
        self.assertEqual(len(conflict.restricted_hospital_assignments), 1)
        self.assertTrue(conflict.escalation_summary.escalation_required)

    def test_08_multi_unit_resource_demand_conflict(self) -> None:
        # EMG-BIG needs 2 ventilators & 4 nurses; EMG-S1 & EMG-S2 need 1 vent & 2 nurses each.
        # All three patients also default to required_specialty="cardiology" with
        # require_staff_on_duty_for_specialties=True (1 cardiologist each), while _hosp("H1")
        # defaults to cardiologists_on_duty=2 — so all 3 resources are genuinely exhausted.
        req = _req(
            [
                _pat("EMG-BIG", "P1", ["H1"], {"H1": 1.0}, requires_ventilator=True, clinician_confirmed_severity="critical", additional_resource_requirements={"min_available_ventilators": 2, "min_nurses": 4}),
                _pat("EMG-S1", "P2", ["H1"], {"H1": 8.0}, requires_ventilator=True, clinician_confirmed_severity="moderate", additional_resource_requirements={"min_available_ventilators": 1, "min_nurses": 2}),
                _pat("EMG-S2", "P3", ["H1"], {"H1": 8.0}, requires_ventilator=True, clinician_confirmed_severity="moderate", additional_resource_requirements={"min_available_ventilators": 1, "min_nurses": 2}),
            ],
            [_hosp("H1", available_icu_beds=4, available_ventilators=2, available_nurses=4)],
        )
        c_rep = build_resource_constraints(req)
        res = solve_optimization(req, constraint_report=c_rep)
        conflict = analyze_resource_conflicts(req, c_rep, res)

        # Stage 1 maximizes assigned count: EMG-S1 + EMG-S2 (2 patients) exhaust 2 vents, 4 nurses & 2 cardiologists!
        self.assertEqual(sorted(a.emergency_id for a in res.patient_assignments), ["EMG-S1", "EMG-S2"])
        self.assertEqual([u.emergency_id for u in res.unassigned_patients], ["EMG-BIG"])
        bottleneck_resources = {b.resource_name for b in conflict.unassigned_conflict_details[0].bottlenecks}
        self.assertEqual(bottleneck_resources, {"ventilators", "nurses", "cardiologists_on_duty"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
