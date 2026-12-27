"""Unit tests for Phase 5 Step 5.2 (Hospital Resource Constraint Builder)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_optimization_engine.resource_constraints import build_resource_constraints
from resource_optimization_engine.schemas import OptimizationHospital, OptimizationRequest


def _hosp(hid: str = "H002", **overrides):
    data = {
        "hospital_id": hid,
        "operating_status": "Operational",
        "available_general_beds": 5,
        "available_icu_beds": 2,
        "available_emergency_beds": 3,
        "available_ventilators": 1,
        "available_doctors": 3,
        "available_nurses": 6,
        "available_emergency_teams": 2,
        "available_specialists": {
            "cardiologists_on_duty": 2,
            "neurologists_on_duty": 1,
            "orthopaedic_specialists_on_duty": 1,
            "trauma_specialists_on_duty": 1,
        },
        "dispatch_capacity_factor": 1.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _limited_hosp(hid: str = "H006", **overrides):
    data = {
        "operating_status": "Temporarily Limited",
        "dispatch_capacity_factor": 0.5,
        "available_general_beds": 2,
        "available_icu_beds": 1,
        "available_emergency_beds": 1,
        "available_ventilators": 1,
    }
    data.update(overrides)
    return _hosp(hid=hid, **data)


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


def _pat(eid: str, pid: str = "PAT-1", **overrides):
    data = {
        "patient_id": pid,
        "emergency_id": eid,
        "clinician_confirmed_severity": "high",
        "confirmed_by_clinician_id": "DR-01",
        "required_specialty": "cardiology",
        "required_bed_type": "icu",
        "requires_icu": True,
        "requires_ventilator": False,
        "compatible_hospital_ids": ["H002"],
        "hospital_travel_costs": [],
    }
    data.update(overrides)
    return data


def _req(patients, hospitals, **overrides):
    data = {
        "optimization_id": "OPT-STEP52-001",
        "patients": patients,
        "hospitals": hospitals,
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return OptimizationRequest.model_validate(data)


class TestResourceConstraintBuilder(unittest.TestCase):
    def test_01_general_icu_ventilator_doctor_nurse_and_specialist_demands_no_double_counting(self) -> None:
        p1 = _pat(
            "EMG-001",
            "PAT-001",
            required_specialty="cardiology",
            additional_required_specialties=["emergency_care"],
            required_bed_type="icu",
            requires_icu=True,
            requires_ventilator=True,
            additional_resource_requirements={
                "min_available_icu_beds": 1,
                "min_available_ventilators": 1,
                "min_emergency_doctors": 2,
                "min_nurses": 3,
                "requires_emergency_team": True,
            },
            compatible_hospital_ids=["H002"],
        )
        p2 = _pat(
            "EMG-002",
            "PAT-002",
            required_specialty="orthopaedics",
            required_bed_type="general",
            requires_icu=False,
            requires_ventilator=False,
            compatible_hospital_ids=["H002"],
        )
        report = build_resource_constraints(_req([p1, p2], [_hosp("H002")]))
        self.assertTrue(report.is_feasible_input)
        self.assertFalse(report.forecast_used_as_capacity)
        self.assertFalse(report.automatic_allocation_performed)
        self.assertTrue(any("SYNTHETIC_DATA_ONLY" in w for w in report.warnings))

        pc1 = next(p for p in report.patient_eligibility_constraints if p.emergency_id == "EMG-001")
        # max(1, 1) == 1 (no double-counting ICU beds, ventilators, or teams!)
        self.assertEqual(pc1.resource_demands["icu_beds"], 1)
        self.assertEqual(pc1.resource_demands["ventilators"], 1)
        self.assertEqual(pc1.resource_demands["doctors"], 2)
        self.assertEqual(pc1.resource_demands["nurses"], 3)
        self.assertEqual(pc1.resource_demands["emergency_teams"], 1)
        self.assertEqual(pc1.resource_demands["cardiologists_on_duty"], 1)

        pc2 = next(p for p in report.patient_eligibility_constraints if p.emergency_id == "EMG-002")
        self.assertEqual(pc2.resource_demands["general_beds"], 1)
        self.assertEqual(pc2.resource_demands["icu_beds"], 0)
        self.assertEqual(pc2.resource_demands["orthopaedic_specialists_on_duty"], 1)

    def test_02_shared_icu_and_ventilator_contention_tracked(self) -> None:
        # Three patients all needing ICU + ventilator; H002 has 2 ICU beds & 1 ventilator!
        patients = [
            _pat(f"EMG-10{i}", f"PAT-10{i}", requires_ventilator=True, compatible_hospital_ids=["H002"])
            for i in (1, 2, 3)
        ]
        report = build_resource_constraints(_req(patients, [_hosp("H002", available_icu_beds=2, available_ventilators=1)]))
        self.assertTrue(report.is_feasible_input)

        icu_c = next(c for c in report.shared_resource_constraints if c.resource_name == "icu_beds")
        self.assertEqual(icu_c.capacity, 2)
        self.assertEqual(icu_c.total_unconstrained_demand, 3)
        self.assertTrue(icu_c.is_contended)
        self.assertEqual(icu_c.patient_demands, {"EMG-101": 1, "EMG-102": 1, "EMG-103": 1})

        vent_c = next(c for c in report.shared_resource_constraints if c.resource_name == "ventilators")
        self.assertEqual(vent_c.capacity, 1)
        self.assertEqual(vent_c.total_unconstrained_demand, 3)
        self.assertTrue(vent_c.is_contended)

        self.assertTrue(any("RESOURCE_CONTENTION:H002:icu_beds" in w for w in report.warnings))
        self.assertTrue(any("RESOURCE_CONTENTION:H002:ventilators" in w for w in report.warnings))

    def test_03_doctor_nurse_and_specialist_shortage_rejects_pair(self) -> None:
        h = _hosp(
            "H002",
            available_doctors=1,
            available_nurses=1,
            available_specialists={"cardiologists_on_duty": 0, "neurologists_on_duty": 0, "orthopaedic_specialists_on_duty": 0, "trauma_specialists_on_duty": 0},
        )
        p = _pat(
            "EMG-201",
            additional_resource_requirements={"min_emergency_doctors": 2, "min_nurses": 3},
            compatible_hospital_ids=["H002"],
        )
        report = build_resource_constraints(_req([p], [h]))
        pair = report.rejected_patient_hospital_pairs[0]
        self.assertIn("INSUFFICIENT_CAPACITY:doctors:1<2", pair.reasons)
        self.assertIn("INSUFFICIENT_CAPACITY:nurses:1<3", pair.reasons)
        self.assertIn("INSUFFICIENT_CAPACITY:cardiologists_on_duty:0<1", pair.reasons)
        self.assertFalse(report.patient_eligibility_constraints[0].has_at_least_one_feasible_hospital)

    def test_04_temporarily_limited_and_completely_unavailable_hospitals(self) -> None:
        p = _pat("EMG-301", compatible_hospital_ids=["H006"])
        report = build_resource_constraints(_req([p], [_limited_hosp("H006"), _unavail_hosp("H017")]))
        self.assertTrue(report.is_feasible_input)

        h006 = next(h for h in report.hospital_capacity_constraints if h.hospital_id == "H006")
        self.assertTrue(h006.accepts_assignments)
        self.assertTrue(h006.is_restricted)
        self.assertEqual(h006.dispatch_capacity_factor, 0.5)
        self.assertTrue(any("TEMPORARILY_LIMITED_DISPATCH_RESTRICTION:H006" in w for w in report.warnings))

        h017 = next(h for h in report.hospital_capacity_constraints if h.hospital_id == "H017")
        self.assertFalse(h017.accepts_assignments)
        rej_h017 = next(r for r in report.rejected_patient_hospital_pairs if r.hospital_id == "H017")
        self.assertIn("INCOMPATIBLE_PATIENT_HOSPITAL_PAIR", rej_h017.reasons)
        self.assertTrue(any("HOSPITAL_NOT_ACCEPTING_ASSIGNMENTS:Completely Unavailable" in x for x in rej_h017.reasons))

        # Tampered Temporarily Limited hospital violating 50% cap fails validation.
        req_bad = _req([p], [_limited_hosp("H006")])
        bad_hosp = req_bad.hospitals[0].model_copy(update={"dispatch_capacity_factor": 0.8})
        req_bad = req_bad.model_copy(update={"hospitals": [bad_hosp]})
        bad_report = build_resource_constraints(req_bad)
        self.assertFalse(bad_report.is_feasible_input)
        self.assertTrue(any("TEMPORARILY_LIMITED_CAP_EXCEEDED" in e for e in bad_report.validation_errors))

    def test_05_incompatible_pair_excluded(self) -> None:
        p = _pat("EMG-401", compatible_hospital_ids=["H002"])
        report = build_resource_constraints(_req([p], [_hosp("H002"), _hosp("H003")]))
        pc = report.patient_eligibility_constraints[0]
        self.assertEqual(pc.feasible_hospital_ids, ["H002"])
        rej = next(r for r in report.rejected_patient_hospital_pairs if r.hospital_id == "H003")
        self.assertIn("INCOMPATIBLE_PATIENT_HOSPITAL_PAIR", rej.reasons)

    def test_06_missing_and_negative_capacity_rejected(self) -> None:
        req = _req([_pat("EMG-501")], [_hosp("H002")])
        # Tamper resource to None (missing)
        tampered_missing = req.hospitals[0].model_copy(update={"available_icu_beds": None})
        rep_missing = build_resource_constraints(req.model_copy(update={"hospitals": [tampered_missing]}))
        self.assertFalse(rep_missing.is_feasible_input)
        self.assertTrue(any("MISSING_RESOURCE:H002:icu_beds" in e for e in rep_missing.validation_errors))
        # Missing resource must NOT be assumed available -> H002 infeasible for ICU patient!
        self.assertEqual(rep_missing.patient_eligibility_constraints[0].feasible_hospital_ids, [])

        # Tamper resource to negative
        tampered_neg = req.hospitals[0].model_copy(update={"available_general_beds": -3})
        rep_neg = build_resource_constraints(req.model_copy(update={"hospitals": [tampered_neg]}))
        self.assertFalse(rep_neg.is_feasible_input)
        self.assertTrue(any("NEGATIVE_RESOURCE_CAPACITY:H002:general_beds:-3" in e for e in rep_neg.validation_errors))

    def test_07_stale_resource_and_forecast_flag_rejected(self) -> None:
        req = _req([_pat("EMG-601")], [_hosp("H002", resource_timestamp_utc="2025-06-29T18:00:00Z")])
        rep_stale = build_resource_constraints(req)
        self.assertFalse(rep_stale.is_feasible_input)
        self.assertTrue(any("STALE_RESOURCE_DATA:H002" in e for e in rep_stale.validation_errors))

        req_fc = _req([_pat("EMG-602")], [_hosp("H002")])
        tampered_fc = req_fc.hospitals[0].model_copy(update={"forecast_used_as_capacity": True})
        rep_fc = build_resource_constraints(req_fc.model_copy(update={"hospitals": [tampered_fc]}))
        self.assertFalse(rep_fc.is_feasible_input)
        self.assertTrue(any("FORECAST_USED_AS_CAPACITY_VIOLATION:H002" in e for e in rep_fc.validation_errors))

    def test_08_deterministic_output(self) -> None:
        # Provide patients and hospitals in different orders; output MUST be bit-identical!
        p_a = _pat("EMG-A", "PAT-A", compatible_hospital_ids=["H003", "H002"])
        p_b = _pat("EMG-B", "PAT-B", compatible_hospital_ids=["H002"])
        h_2 = _hosp("H002")
        h_3 = _hosp("H003")

        r1 = build_resource_constraints(_req([p_a, p_b], [h_2, h_3]))
        r2 = build_resource_constraints(_req([p_b, p_a], [h_3, h_2]))
        self.assertEqual(r1, r2)
        self.assertEqual(
            json.dumps(r1.model_dump(mode="json"), sort_keys=True),
            json.dumps(r2.model_dump(mode="json"), sort_keys=True),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
