"""Step 5.4 tests: multi-patient contention, hardening, stress, and batch builder.

Covers all gaps identified in the pre-Step-5.4 inspection without duplicating
``test_solver.py``. Note: tests requiring OR-Tools native DLLs must be run in
an environment where OR-Tools DLLs are allowed (e.g., Google Colab / Linux).
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from ortools.sat.python import cp_model

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.resource_constraints import build_resource_constraints
from resource_optimization_engine.schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationStatus,
    SolverStatus,
)
from resource_optimization_engine.solver import solve_optimization

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"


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


def _pat(eid: str, pid: str, compatible: list[str], costs: dict[str, float] | None = None, **overrides):
    cost_list = [
        {"hospital_id": hid, "distance_km": float(costs[hid]), "travel_cost": float(costs[hid])}
        for hid in compatible
        if costs and hid in costs
    ]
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
        "hospital_travel_costs": cost_list,
    }
    data.update(overrides)
    return data


def _req(patients, hospitals, **overrides):
    data = {
        "optimization_id": "OPT-STEP54-001",
        "patients": patients,
        "hospitals": hospitals,
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_optimization_time_seconds": 10.0,
    }
    data.update(overrides)
    return OptimizationRequest.model_validate(data)


class TestMultiPatientAssignmentStep54(unittest.TestCase):
    def test_01_cross_resource_contention_across_hospitals(self) -> None:
        # H_A has ICU beds but 0 vents; H_B has ICU + vents but 0 cardiologists; H_C has all.
        # P1 (cardiac+ICU+vent) can ONLY fit H_C.
        # P2 (cardiac+ICU, no vent) fits H_A or H_C -> solver should put P2 at H_A so P1 gets H_C!
        req = _req(
            [
                _pat("EMG-VENT", "PAT-1", ["H_A", "H_B", "H_C"], {"H_A": 1.0, "H_B": 2.0, "H_C": 10.0}, requires_ventilator=True, clinician_confirmed_severity="critical"),
                _pat("EMG-NOVENT", "PAT-2", ["H_A", "H_B", "H_C"], {"H_A": 8.0, "H_B": 2.0, "H_C": 3.0}, requires_ventilator=False, clinician_confirmed_severity="moderate"),
            ],
            [
                _hosp("H_A", available_icu_beds=1, available_ventilators=0),
                _hosp("H_B", available_icu_beds=1, available_ventilators=1, available_specialists={"cardiologists_on_duty": 0, "neurologists_on_duty": 0, "orthopaedic_specialists_on_duty": 0, "trauma_specialists_on_duty": 0}),
                _hosp("H_C", available_icu_beds=1, available_ventilators=1),
            ],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        assign = {a.emergency_id: a.assigned_hospital_id for a in res.patient_assignments}
        self.assertEqual(assign, {"EMG-VENT": "H_C", "EMG-NOVENT": "H_A"})
        self.assertTrue(res.constraint_validation_summary.all_constraints_satisfied)

    def test_02_mixed_bed_types_competing_for_shared_staff(self) -> None:
        # 3 patients with DIFFERENT bed types (general, emergency, icu) all share 2 doctors / 4 nurses / 2 teams.
        req = _req(
            [
                _pat("EMG-ICU", "P1", ["H1"], {"H1": 5.0}, required_specialty="cardiology", required_bed_type="icu", requires_icu=True, clinician_confirmed_severity="critical", additional_resource_requirements={"min_emergency_doctors": 1, "min_nurses": 2, "requires_emergency_team": True}),
                _pat("EMG-ED", "P2", ["H1"], {"H1": 4.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="high", additional_resource_requirements={"min_emergency_doctors": 1, "min_nurses": 2, "requires_emergency_team": True}),
                _pat("EMG-GEN", "P3", ["H1"], {"H1": 1.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False, clinician_confirmed_severity="low", additional_resource_requirements={"min_emergency_doctors": 1, "min_nurses": 2, "requires_emergency_team": True}),
            ],
            [
                _hosp("H1", available_general_beds=5, available_icu_beds=5, available_emergency_beds=5, available_doctors=2, available_nurses=4, available_emergency_teams=2),
            ],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        # Only 2 fit because of shared doctors/nurses/teams -> critical + high win!
        self.assertEqual(sorted(a.emergency_id for a in res.patient_assignments), ["EMG-ED", "EMG-ICU"])
        self.assertEqual([u.emergency_id for u in res.unassigned_patients], ["EMG-GEN"])
        u = res.hospital_resource_utilization[0]
        self.assertEqual(u.doctors.allocated, 2)
        self.assertEqual(u.nurses.allocated, 4)
        self.assertEqual(u.emergency_teams.allocated, 2)

    def test_03_general_and_emergency_bed_contention(self) -> None:
        req = _req(
            [
                _pat("EMG-G1", "P1", ["H1"], {"H1": 10.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False, clinician_confirmed_severity="high"),
                _pat("EMG-G2", "P2", ["H1"], {"H1": 2.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False, clinician_confirmed_severity="low"),
                _pat("EMG-E1", "P3", ["H1"], {"H1": 9.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="critical"),
                _pat("EMG-E2", "P4", ["H1"], {"H1": 1.0}, required_specialty="trauma_care", required_bed_type="emergency", requires_icu=False, clinician_confirmed_severity="moderate"),
            ],
            [_hosp("H1", available_general_beds=1, available_emergency_beds=1)],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        self.assertEqual(sorted(a.emergency_id for a in res.patient_assignments), ["EMG-E1", "EMG-G1"])
        u = res.hospital_resource_utilization[0]
        self.assertEqual(u.general_beds.allocated, 1)
        self.assertEqual(u.emergency_beds.allocated, 1)

    def test_04_large_batch_stress_15_patients_10_hospitals(self) -> None:
        hospitals = [
            _hosp(
                f"H{i:03d}",
                available_general_beds=1 + (i % 3),
                available_icu_beds=1 + (i % 2),
                available_emergency_beds=1 + (i % 2),
                available_ventilators=1,
                available_doctors=3,
                available_nurses=6,
                available_emergency_teams=2,
                available_specialists={
                    "cardiologists_on_duty": 1 + (i % 2),
                    "neurologists_on_duty": 1,
                    "orthopaedic_specialists_on_duty": 1 + (i % 2),
                    "trauma_specialists_on_duty": 1,
                },
            )
            for i in range(1, 11)
        ]
        # Exclude H010 from operating (Unavailable) to double-check exclusion under scale.
        hospitals[-1] = {
            "hospital_id": "H010",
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
        open_ids = [f"H{i:03d}" for i in range(1, 10)]
        severities = ["low", "moderate", "high", "critical"]
        specs = [
            ("cardiology", "icu", True, True),
            ("neurology", "icu", True, False),
            ("trauma_care", "emergency", False, False),
            ("orthopaedics", "general", False, False),
        ]
        patients = []
        for idx in range(15):
            spec, bed_type, req_icu, req_vent = specs[idx % len(specs)]
            compat = [open_ids[(idx + k) % len(open_ids)] for k in range(5)]
            costs = {hid: float((idx * 7 + int(hid[1:]) * 3) % 40 + 1) for hid in compat}
            patients.append(
                _pat(
                    f"EMG-{idx + 1:03d}",
                    f"PAT-{idx + 1:03d}",
                    compat,
                    costs,
                    required_specialty=spec,
                    required_bed_type=bed_type,
                    requires_icu=req_icu,
                    requires_ventilator=req_vent,
                    clinician_confirmed_severity=severities[idx % 4],
                    additional_resource_requirements={"min_nurses": 1, "min_emergency_doctors": 1},
                )
            )
        req = _req(patients, hospitals, optimization_id="OPT-STRESS-15x10")
        r1 = solve_optimization(req)
        r2 = solve_optimization(req)

        self.assertIn(r1.optimization_status, (OptimizationStatus.OPTIMAL, OptimizationStatus.FEASIBLE))
        self.assertEqual(len(r1.patient_assignments) + len(r1.unassigned_patients), 15)
        self.assertTrue(r1.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(r1.constraint_validation_summary.no_over_allocation)
        self.assertTrue(r1.constraint_validation_summary.no_unavailable_hospital_assignments)
        self.assertTrue(r1.constraint_validation_summary.no_duplicate_patient_assignments)
        self.assertNotIn("H010", {a.assigned_hospital_id for a in r1.patient_assignments})
        self.assertFalse(r1.automatic_dispatch_performed)
        self.assertTrue(r1.requires_human_approval)
        # Determinism check
        self.assertEqual(r1.patient_assignments, r2.patient_assignments)
        self.assertEqual(r1.objective_value, r2.objective_value)

    def test_05_stage2_and_stage3_timeout_fallbacks(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H1"], {"H1": 5.0})],
            [_hosp("H1")],
        )
        orig_solve = cp_model.CpSolver.solve

        # Stage 1 succeeds, Stage 2 times out (UNKNOWN) -> FEASIBLE fallback.
        call_count = {"n": 0}
        def fake_stage2_timeout(self_solver, model):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return orig_solve(self_solver, model)
            return cp_model.UNKNOWN

        with patch.object(cp_model.CpSolver, "solve", fake_stage2_timeout):
            res2 = solve_optimization(req)
        self.assertEqual(res2.optimization_status, OptimizationStatus.FEASIBLE)
        self.assertEqual(res2.solver_status, SolverStatus.FEASIBLE)
        self.assertEqual(len(res2.patient_assignments), 1)
        self.assertTrue(any("STAGE2_SEVERITY_TIMED_OUT_USING_STAGE1_SOLUTION" in w for w in res2.warnings))

        # Stage 1 & 2 succeed, Stage 3 times out (UNKNOWN) -> FEASIBLE fallback.
        call_count["n"] = 0
        def fake_stage3_timeout(self_solver, model):
            call_count["n"] += 1
            if call_count["n"] in (1, 2):
                return orig_solve(self_solver, model)
            return cp_model.UNKNOWN

        with patch.object(cp_model.CpSolver, "solve", fake_stage3_timeout):
            res3 = solve_optimization(req)
        self.assertEqual(res3.optimization_status, OptimizationStatus.FEASIBLE)
        self.assertEqual(res3.solver_status, SolverStatus.FEASIBLE)
        self.assertEqual(len(res3.patient_assignments), 1)
        self.assertTrue(any("STAGE3_COST_TIMED_OUT_USING_STAGE2_SOLUTION" in w for w in res3.warnings))

    def test_06_minimize_total_cost_objective_skips_severity_stage(self) -> None:
        # Both compete for 1 ICU bed: low-severity is MUCH closer (1.0 vs 25.0).
        # Under MINIMIZE_TOTAL_COST, Stage 1 locks count=1 and Stage 3 picks low (cost 1.0)!
        req = _req(
            [
                _pat("EMG-CRIT", "P1", ["H1"], {"H1": 25.0}, clinician_confirmed_severity="critical"),
                _pat("EMG-LOW", "P2", ["H1"], {"H1": 1.0}, clinician_confirmed_severity="low"),
            ],
            [_hosp("H1", available_icu_beds=1)],
            optimization_objective=OptimizationObjective.MINIMIZE_TOTAL_COST,
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].emergency_id, "EMG-LOW")
        self.assertEqual(res.objective_value, 1.0)

    def test_07_duplicate_patient_id_with_distinct_emergency_ids(self) -> None:
        # Same patient_id with two distinct emergency_ids MUST both be modeled cleanly.
        req = _req(
            [
                _pat("EMG-A", "SAME-PAT", ["H1"], {"H1": 5.0}, required_specialty="cardiology", required_bed_type="icu", requires_icu=True),
                _pat("EMG-B", "SAME-PAT", ["H2"], {"H2": 6.0}, required_specialty="orthopaedics", required_bed_type="general", requires_icu=False),
            ],
            [_hosp("H1"), _hosp("H2")],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        self.assertEqual(
            sorted(a.emergency_id for a in res.patient_assignments),
            ["EMG-A", "EMG-B"],
        )

    def test_08_constraint_report_identity_mismatch_rejected(self) -> None:
        req_a = _req([_pat("EMG-A", "P1", ["H1"], {"H1": 5.0})], [_hosp("H1")], optimization_id="OPT-A")
        req_b = _req([_pat("EMG-B", "P2", ["H2"], {"H2": 5.0})], [_hosp("H2")], optimization_id="OPT-B")
        c_rep_b = build_resource_constraints(req_b)

        res = solve_optimization(req_a, constraint_report=c_rep_b)
        self.assertEqual(res.optimization_status, OptimizationStatus.INVALID_REQUEST)
        self.assertEqual(res.solver_status, SolverStatus.NOT_RUN)
        self.assertEqual(res.patient_assignments, [])
        self.assertFalse(res.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(any("CONSTRAINT_REPORT_ID_MISMATCH" in v for v in res.constraint_validation_summary.violations))

    def test_09_missing_travel_cost_rejected_never_defaults_to_zero(self) -> None:
        # Compatible with H1 and H2, but travel_cost missing for H2!
        req = _req(
            [_pat("EMG-1", "P1", ["H1", "H2"], {"H1": 10.0})],  # H2 missing cost!
            [_hosp("H1"), _hosp("H2")],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.INVALID_REQUEST)
        self.assertEqual(res.solver_status, SolverStatus.NOT_RUN)
        self.assertEqual(res.patient_assignments, [])
        self.assertIsNone(res.objective_value)
        self.assertTrue(any("MISSING_TRAVEL_COST:EMG-1:H2" in v for v in res.constraint_validation_summary.violations))

    def test_10_end_to_end_batch_builder_integration(self) -> None:
        if not REPORT_JSON_PATH.is_file():
            self.skipTest("Phase 3 hospital_intelligence_report.json not present in this environment.")
        raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        requests = [
            PatientDispatchRequest.model_validate({
                "patient_id": "PAT-BB-1",
                "emergency_id": "EMG-BB-1",
                "latitude": 13.0827,
                "longitude": 80.2707,
                "emergency_category": "cardiac",
                "clinician_confirmed_severity": "critical",
                "confirmed_by_clinician_id": "DR-CARD-01",
                "required_specialty": "cardiology",
                "requires_icu": True,
                "requires_ventilator": True,
                "required_bed_type": "icu",
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            }),
            PatientDispatchRequest.model_validate({
                "patient_id": "PAT-BB-2",
                "emergency_id": "EMG-BB-2",
                "latitude": 12.9716,
                "longitude": 77.5946,
                "emergency_category": "trauma",
                "clinician_confirmed_severity": "high",
                "confirmed_by_clinician_id": "DR-ER-02",
                "required_specialty": "trauma_care",
                "requires_icu": False,
                "requires_ventilator": False,
                "required_bed_type": "emergency",
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            }),
            PatientDispatchRequest.model_validate({
                "patient_id": "PAT-BB-1",  # Same patient_id, distinct emergency_id!
                "emergency_id": "EMG-BB-3",
                "latitude": 19.0760,
                "longitude": 72.8777,
                "emergency_category": "orthopaedic",
                "clinician_confirmed_severity": "moderate",
                "confirmed_by_clinician_id": "DR-ORTHO-03",
                "required_specialty": "orthopaedics",
                "requires_icu": False,
                "requires_ventilator": False,
                "required_bed_type": "general",
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            }),
        ]

        opt_req = build_optimization_request_from_phase4(
            optimization_id="OPT-BB-E2E-001",
            requests=requests,
            hospital_snapshot_or_report=raw_report,
        )
        self.assertEqual(len(opt_req.patients), 3)
        self.assertEqual(len(opt_req.hospitals), 50)
        for p in opt_req.patients:
            self.assertNotIn("H017", p.compatible_hospital_ids)
            self.assertNotIn("H043", p.compatible_hospital_ids)
            # Every compatible hospital MUST have a Haversine travel cost entry!
            self.assertEqual(set(p.compatible_hospital_ids), set(p.travel_cost_map().keys()))

        res = solve_optimization(opt_req)
        self.assertIn(res.optimization_status, (OptimizationStatus.OPTIMAL, OptimizationStatus.FEASIBLE))
        self.assertTrue(res.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(res.constraint_validation_summary.no_unavailable_hospital_assignments)
        self.assertFalse(res.automatic_dispatch_performed)
        self.assertTrue(res.requires_human_approval)


if __name__ == "__main__":
    unittest.main(verbosity=2)
