"""Unit tests for Phase 5 Step 5.3 (Google OR-Tools CP-SAT Optimization Solver)."""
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

from resource_optimization_engine.schemas import (
    OptimizationObjective,
    OptimizationRequest,
    OptimizationStatus,
    SolverStatus,
)
from resource_optimization_engine.solver import solve_optimization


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
        "optimization_id": "OPT-STEP53-001",
        "patients": patients,
        "hospitals": hospitals,
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_optimization_time_seconds": 5.0,
    }
    data.update(overrides)
    return OptimizationRequest.model_validate(data)


class TestCPSATSolver(unittest.TestCase):
    def test_01_basic_optimal_assignment_and_no_auto_dispatch(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H002", "H003"], {"H002": 10.0, "H003": 25.0})],
            [_hosp("H002"), _hosp("H003")],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        self.assertEqual(res.solver_status, SolverStatus.OPTIMAL)
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].assigned_hospital_id, "H002")
        self.assertEqual(res.objective_value, 10.0)
        self.assertEqual(res.unassigned_patients, [])
        self.assertTrue(res.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(res.requires_human_approval)
        self.assertFalse(res.automatic_dispatch_performed)
        self.assertFalse(res.bed_reserved)
        self.assertFalse(res.ambulance_dispatched)
        self.assertFalse(res.forecast_used_as_capacity)
        json.dumps(res.model_dump(mode="json"))

    def test_02_multiple_patients_and_hospitals_travel_cost_optimization(self) -> None:
        # P1 cheaper at H002 (5 vs 15); P2 cheaper at H003 (8 vs 12). Optimal = 5 + 8 = 13.
        # Even if P2 were also slightly closer to H002 (e.g., H002=6, H003=8 vs P1 H002=5, H003=30),
        # global optimum puts P1->H002 and P2->H003 (5+8=13 < 30+6=36) when H002 has 1 ICU bed!
        req = _req(
            [
                _pat("EMG-1", "PAT-1", ["H002", "H003"], {"H002": 5.0, "H003": 30.0}),
                _pat("EMG-2", "PAT-2", ["H002", "H003"], {"H002": 6.0, "H003": 8.0}),
            ],
            [
                _hosp("H002", available_icu_beds=1),
                _hosp("H003", available_icu_beds=1),
            ],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        assign = {a.emergency_id: a.assigned_hospital_id for a in res.patient_assignments}
        self.assertEqual(assign, {"EMG-1": "H002", "EMG-2": "H003"})
        self.assertEqual(res.objective_value, 13.0)

    def test_03_shared_icu_capacity_and_unassigned_patient(self) -> None:
        req = _req(
            [
                _pat("EMG-1", "PAT-1", ["H002"], {"H002": 5.0}, clinician_confirmed_severity="critical"),
                _pat("EMG-2", "PAT-2", ["H002"], {"H002": 2.0}, clinician_confirmed_severity="low"),
            ],
            [_hosp("H002", available_icu_beds=1)],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        # Critical patient MUST win the single ICU bed even though low-severity patient is closer!
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].emergency_id, "EMG-1")
        self.assertEqual(len(res.unassigned_patients), 1)
        self.assertEqual(res.unassigned_patients[0].emergency_id, "EMG-2")
        h2_util = next(u for u in res.hospital_resource_utilization if u.hospital_id == "H002")
        self.assertEqual(h2_util.icu_beds.allocated, 1)
        self.assertEqual(h2_util.icu_beds.remaining, 0)
        self.assertEqual(h2_util.icu_beds.utilization_ratio, 1.0)

    def test_04_shared_ventilator_capacity(self) -> None:
        req = _req(
            [
                _pat("EMG-1", "PAT-1", ["H002"], {"H002": 3.0}, requires_ventilator=True, clinician_confirmed_severity="high"),
                _pat("EMG-2", "PAT-2", ["H002"], {"H002": 1.0}, requires_ventilator=True, clinician_confirmed_severity="moderate"),
            ],
            [_hosp("H002", available_icu_beds=5, available_ventilators=1)],
        )
        res = solve_optimization(req)
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].emergency_id, "EMG-1")
        h2_util = next(u for u in res.hospital_resource_utilization if u.hospital_id == "H002")
        self.assertEqual(h2_util.ventilators.allocated, 1)
        self.assertEqual(h2_util.ventilators.remaining, 0)

    def test_05_doctor_nurse_and_specialist_constraints(self) -> None:
        # H002 has 1 cardiologist, 2 doctors, 4 nurses -> only 1 cardiology patient needing 2 doctors & 4 nurses fits.
        req = _req(
            [
                _pat(
                    "EMG-1",
                    "PAT-1",
                    ["H002"],
                    {"H002": 4.0},
                    clinician_confirmed_severity="high",
                    additional_resource_requirements={"min_emergency_doctors": 2, "min_nurses": 4},
                ),
                _pat(
                    "EMG-2",
                    "PAT-2",
                    ["H002"],
                    {"H002": 2.0},
                    clinician_confirmed_severity="low",
                    additional_resource_requirements={"min_emergency_doctors": 1, "min_nurses": 2},
                ),
            ],
            [
                _hosp(
                    "H002",
                    available_icu_beds=5,
                    available_doctors=2,
                    available_nurses=4,
                    available_specialists={
                        "cardiologists_on_duty": 1,
                        "neurologists_on_duty": 0,
                        "orthopaedic_specialists_on_duty": 0,
                        "trauma_specialists_on_duty": 0,
                    },
                )
            ],
        )
        res = solve_optimization(req)
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].emergency_id, "EMG-1")
        u = res.hospital_resource_utilization[0]
        self.assertEqual(u.doctors.allocated, 2)
        self.assertEqual(u.nurses.allocated, 4)
        self.assertEqual(u.cardiologists.allocated, 1)

    def test_06_incompatible_pairs_and_unavailable_hospitals_never_assigned(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H002"], {"H002": 50.0})],
            [_hosp("H002"), _hosp("H003"), _unavail_hosp("H017")],
        )
        res = solve_optimization(req)
        self.assertEqual(res.patient_assignments[0].assigned_hospital_id, "H002")
        self.assertTrue(res.constraint_validation_summary.only_compatible_assignments)
        self.assertTrue(res.constraint_validation_summary.no_unavailable_hospital_assignments)

    def test_07_temporarily_limited_hospital_respects_cap_and_warning(self) -> None:
        req = _req(
            [
                _pat("EMG-1", "PAT-1", ["H006"], {"H006": 5.0}),
                _pat("EMG-2", "PAT-2", ["H006"], {"H006": 6.0}),
            ],
            [_limited_hosp("H006", available_icu_beds=1)],
        )
        res = solve_optimization(req)
        self.assertEqual(len(res.patient_assignments), 1)
        self.assertEqual(res.patient_assignments[0].operating_status, "Temporarily Limited")
        self.assertTrue(any("TEMPORARILY_LIMITED_50_PERCENT_CAP_APPLIED" in n for n in res.patient_assignments[0].assignment_notes))
        self.assertTrue(res.constraint_validation_summary.limited_capacity_restrictions_respected)

    def test_08_no_feasible_assignment_returns_no_compatible(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H002"], {"H002": 1.0})],
            [_hosp("H002", available_icu_beds=0)],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS)
        self.assertEqual(res.patient_assignments, [])
        self.assertEqual(len(res.unassigned_patients), 1)
        self.assertTrue(res.requires_human_approval)

    def test_09_stale_resource_rejected(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H002"], {"H002": 1.0})],
            [_hosp("H002", resource_timestamp_utc="2025-06-29T18:00:00Z")],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.STALE_DATA_REJECTED)
        self.assertEqual(res.solver_status, SolverStatus.NOT_RUN)
        self.assertEqual(res.patient_assignments, [])

    def test_10_solver_timeout_handled_safely(self) -> None:
        req = _req(
            [_pat("EMG-1", "PAT-1", ["H002"], {"H002": 5.0})],
            [_hosp("H002")],
        )
        with patch.object(cp_model.CpSolver, "solve", return_value=cp_model.UNKNOWN):
            res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.SOLVER_TIMEOUT)
        self.assertEqual(res.solver_status, SolverStatus.UNKNOWN)
        self.assertEqual(res.patient_assignments, [])
        self.assertEqual(len(res.unassigned_patients), 1)

    def test_11_deterministic_across_repeated_runs(self) -> None:
        req = _req(
            [
                _pat("EMG-1", "PAT-1", ["H002", "H003"], {"H002": 5.0, "H003": 5.0}, clinician_confirmed_severity="high"),
                _pat("EMG-2", "PAT-2", ["H002", "H003"], {"H002": 5.0, "H003": 5.0}, clinician_confirmed_severity="high"),
            ],
            [_hosp("H002", available_icu_beds=1), _hosp("H003", available_icu_beds=1)],
        )
        r1 = solve_optimization(req)
        r2 = solve_optimization(req)
        self.assertEqual(r1.patient_assignments, r2.patient_assignments)
        self.assertEqual(r1.objective_value, r2.objective_value)

    def test_12_stage1_count_beats_severity_and_cost(self) -> None:
        # Critical patient uses 2 ICU beds; two low-severity patients use 1 ICU bed each.
        # Stage 1 MUST maximize assigned count (2 low > 1 critical)!
        req = _req(
            [
                _pat(
                    "EMG-CRIT",
                    "PAT-C",
                    ["H002"],
                    {"H002": 1.0},
                    clinician_confirmed_severity="critical",
                    additional_resource_requirements={"min_available_icu_beds": 2},
                ),
                _pat("EMG-L1", "PAT-L1", ["H002"], {"H002": 20.0}, clinician_confirmed_severity="low"),
                _pat("EMG-L2", "PAT-L2", ["H002"], {"H002": 20.0}, clinician_confirmed_severity="low"),
            ],
            [_hosp("H002", available_icu_beds=2, available_specialists={"cardiologists_on_duty": 2, "neurologists_on_duty": 0, "orthopaedic_specialists_on_duty": 0, "trauma_specialists_on_duty": 0})],
        )
        res = solve_optimization(req)
        self.assertEqual(res.optimization_status, OptimizationStatus.OPTIMAL)
        self.assertEqual(
            sorted(a.emergency_id for a in res.patient_assignments),
            ["EMG-L1", "EMG-L2"],
        )
        self.assertEqual(res.objective_value, 40.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
