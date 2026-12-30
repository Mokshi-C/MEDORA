"""Unit tests for Phase 5 Step 5.1 (Resource Optimization Schemas)."""
from __future__ import annotations

import json
import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_optimization_engine import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    HospitalTravelCost,
    OptimizationHospital,
    OptimizationObjective,
    OptimizationPatient,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    ResourceUtilization,
    SolverStatus,
    SpecialistAvailability,
    UnassignedPatient,
)


def _sample_patient(**overrides):
    data = {
        "patient_id": "PAT-001",
        "emergency_id": "EMG-001",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-ER-01",
        "required_specialty": "cardiology",
        "required_bed_type": "icu",
        "requires_icu": True,
        "requires_ventilator": True,
        "compatible_hospital_ids": ["H002", "H006"],
        "hospital_travel_costs": [
            {"hospital_id": "H002", "distance_km": 12.5, "travel_cost": 12.5},
            {"hospital_id": "H006", "distance_km": 18.0, "travel_cost": 18.0},
        ],
    }
    data.update(overrides)
    return data


def _sample_hospital(hid: str = "H002", **overrides):
    data = {
        "hospital_id": hid,
        "operating_status": "Operational",
        "available_general_beds": 10,
        "available_icu_beds": 4,
        "available_emergency_beds": 3,
        "available_ventilators": 2,
        "available_doctors": 4,
        "available_nurses": 8,
        "available_emergency_teams": 2,
        "available_specialists": {
            "cardiologists_on_duty": 1,
            "neurologists_on_duty": 1,
            "orthopaedic_specialists_on_duty": 0,
            "trauma_specialists_on_duty": 1,
        },
        "dispatch_capacity_factor": 1.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _sample_limited_hospital(hid: str = "H006", **overrides):
    data = {
        "operating_status": "Temporarily Limited",
        "dispatch_capacity_factor": 0.5,
    }
    data.update(overrides)
    return _sample_hospital(hid=hid, **data)


def _sample_unavailable_hospital(hid: str = "H017"):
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


def _zero_util() -> dict:
    return {"available": 0, "allocated": 0, "remaining": 0, "utilization_ratio": 0.0}


class TestOptimizationSchemas(unittest.TestCase):
    def test_01_valid_optimization_request_and_json_roundtrip(self) -> None:
        req = OptimizationRequest.model_validate({
            "optimization_id": "OPT-2025-0001",
            "patients": [
                _sample_patient(),
                _sample_patient(
                    patient_id="PAT-002",
                    emergency_id="EMG-002",
                    clinician_confirmed_severity="moderate",
                    required_specialty="emergency_care",
                    required_bed_type="general",
                    requires_icu=False,
                    requires_ventilator=False,
                    compatible_hospital_ids=["H002"],
                    hospital_travel_costs=[{"hospital_id": "H002", "distance_km": 5.0, "travel_cost": 5.0}],
                ),
            ],
            "hospitals": [
                _sample_hospital("H002"),
                _sample_limited_hospital("H006"),
                _sample_unavailable_hospital("H017"),
            ],
            "optimization_objective": "maximize_assigned_then_minimize_cost",
            "request_timestamp_utc": "2025-06-30T01:30:00+05:30",
            "max_optimization_time_seconds": 15.0,
        })
        self.assertEqual(req.optimization_id, "OPT-2025-0001")
        self.assertEqual(req.request_timestamp_utc, datetime(2025, 6, 29, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(len(req.patients), 2)
        self.assertEqual(len(req.hospitals), 3)
        self.assertEqual(req.optimization_objective, OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST)

        raw = json.dumps(req.model_dump(mode="json"))
        self.assertEqual(OptimizationRequest.model_validate_json(raw), req)

    def test_02_patient_validation_rules(self) -> None:
        # AI/LLM clinician rejected
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(_sample_patient(confirmed_by_clinician_id="llm"))
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(_sample_patient(llm_determined_severity=True))
        # Bed/ICU conflict rejected
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(_sample_patient(required_bed_type="general", requires_icu=True))
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(_sample_patient(required_bed_type="icu", requires_icu=False))
        # Travel cost for incompatible hospital rejected
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(
                _sample_patient(
                    compatible_hospital_ids=["H002"],
                    hospital_travel_costs=[{"hospital_id": "H099", "distance_km": 5.0, "travel_cost": 5.0}],
                )
            )
        # Non-finite travel cost rejected
        with self.assertRaises(ValidationError):
            HospitalTravelCost(hospital_id="H002", distance_km=math.nan, travel_cost=1.0)
        # Duplicate specialty rejected
        with self.assertRaises(ValidationError):
            OptimizationPatient.model_validate(
                _sample_patient(additional_required_specialties=["cardiology"])
            )

    def test_03_hospital_operating_status_and_provenance_rules(self) -> None:
        # Completely Unavailable with non-zero beds or factor rejected
        with self.assertRaises(ValidationError):
            OptimizationHospital.model_validate(
                {**_sample_unavailable_hospital(), "available_general_beds": 1}
            )
        with self.assertRaises(ValidationError):
            OptimizationHospital.model_validate(
                {**_sample_unavailable_hospital(), "dispatch_capacity_factor": 0.5}
            )
        # Temporarily Limited exceeding 50% cap rejected
        with self.assertRaises(ValidationError):
            OptimizationHospital.model_validate(
                _sample_limited_hospital(dispatch_capacity_factor=0.75)
            )
        # Synthetic + confirmed live contradiction rejected
        with self.assertRaises(ValidationError):
            OptimizationHospital.model_validate(
                _sample_hospital(is_synthetic=True, is_confirmed_live_availability=True)
            )
        # Naive resource timestamp rejected
        with self.assertRaises(ValidationError):
            OptimizationHospital.model_validate(
                _sample_hospital(resource_timestamp_utc="2025-06-29 20:00:00")
            )

    def test_04_request_batch_integrity_rules(self) -> None:
        # Duplicate emergency_id rejected
        with self.assertRaises(ValidationError):
            OptimizationRequest.model_validate({
                "optimization_id": "OPT-DUP",
                "patients": [_sample_patient(), _sample_patient()],
                "hospitals": [_sample_hospital("H002"), _sample_limited_hospital("H006")],
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            })
        # Duplicate hospital_id rejected
        with self.assertRaises(ValidationError):
            OptimizationRequest.model_validate({
                "optimization_id": "OPT-DUP-H",
                "patients": [_sample_patient(compatible_hospital_ids=["H002"], hospital_travel_costs=[])],
                "hospitals": [_sample_hospital("H002"), _sample_hospital("H002")],
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            })
        # Patient referencing unknown hospital rejected
        with self.assertRaises(ValidationError):
            OptimizationRequest.model_validate({
                "optimization_id": "OPT-UNK",
                "patients": [_sample_patient(compatible_hospital_ids=["H999"], hospital_travel_costs=[])],
                "hospitals": [_sample_hospital("H002")],
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            })
        # Patient listing Completely Unavailable hospital as compatible rejected
        with self.assertRaises(ValidationError):
            OptimizationRequest.model_validate({
                "optimization_id": "OPT-UNAVAIL",
                "patients": [
                    _sample_patient(
                        compatible_hospital_ids=["H017"],
                        hospital_travel_costs=[{"hospital_id": "H017", "distance_km": 1.0, "travel_cost": 1.0}],
                    )
                ],
                "hospitals": [_sample_unavailable_hospital("H017")],
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
            })
        # Invalid max_optimization_time_seconds rejected
        with self.assertRaises(ValidationError):
            OptimizationRequest.model_validate({
                "optimization_id": "OPT-BADT",
                "patients": [_sample_patient(compatible_hospital_ids=["H002"], hospital_travel_costs=[])],
                "hospitals": [_sample_hospital("H002")],
                "request_timestamp_utc": "2025-06-29T20:00:00Z",
                "max_optimization_time_seconds": 0.0,
            })

    def test_05_optimization_result_and_utilization_invariants(self) -> None:
        result = OptimizationResult(
            optimization_id="OPT-2025-0001",
            optimization_status=OptimizationStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
            objective_value=12.5,
            patient_assignments=[
                PatientAssignment(
                    patient_id="PAT-001",
                    emergency_id="EMG-001",
                    assigned_hospital_id="H002",
                    operating_status="Operational",
                    required_bed_type="icu",
                    uses_icu=True,
                    uses_ventilator=True,
                    distance_km=12.5,
                    travel_cost=12.5,
                )
            ],
            unassigned_patients=[
                UnassignedPatient(
                    patient_id="PAT-002",
                    emergency_id="EMG-002",
                    clinician_confirmed_severity="moderate",
                    reasons=["NO_REMAINING_CAPACITY"],
                )
            ],
            hospital_resource_utilization=[
                HospitalResourceUtilization(
                    hospital_id="H002",
                    operating_status="Operational",
                    assigned_patient_count=1,
                    general_beds=_zero_util(),
                    icu_beds={"available": 4, "allocated": 1, "remaining": 3, "utilization_ratio": 0.25},
                    emergency_beds=_zero_util(),
                    ventilators={"available": 2, "allocated": 1, "remaining": 1, "utilization_ratio": 0.5},
                    doctors=_zero_util(),
                    nurses=_zero_util(),
                    emergency_teams=_zero_util(),
                    cardiologists={"available": 1, "allocated": 1, "remaining": 0, "utilization_ratio": 1.0},
                    neurologists=_zero_util(),
                    orthopaedic_specialists=_zero_util(),
                    trauma_specialists=_zero_util(),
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
        self.assertFalse(result.automatic_dispatch_performed)
        self.assertTrue(result.requires_human_approval)
        self.assertFalse(result.bed_reserved)
        self.assertFalse(result.ambulance_dispatched)
        self.assertTrue(result.is_synthetic_data)
        self.assertFalse(result.is_live_hospital_data)

        # Over-allocation rejected
        with self.assertRaises(ValidationError):
            ResourceUtilization(available=2, allocated=3, remaining=0, utilization_ratio=1.0)
        # Remaining mismatch rejected
        with self.assertRaises(ValidationError):
            ResourceUtilization(available=4, allocated=1, remaining=2, utilization_ratio=0.25)

        # Same patient both assigned and unassigned rejected
        with self.assertRaises(ValidationError):
            OptimizationResult.model_validate({
                **result.model_dump(mode="python"),
                "unassigned_patients": [
                    {
                        "patient_id": "PAT-001",
                        "emergency_id": "EMG-001",
                        "clinician_confirmed_severity": "critical",
                        "reasons": ["CONFLICT"],
                    }
                ],
            })

        # all_constraints_satisfied=True with violations rejected
        with self.assertRaises(ValidationError):
            ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=False,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
                violations=["OVER_ALLOCATION:H002:icu_beds"],
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
