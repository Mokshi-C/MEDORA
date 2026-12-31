"""Unit tests for the Phase 4 patient dispatch request Pydantic schema."""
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

from hospital_intelligence_agent.schemas import (
    DispatchRequestConstraints as Phase3Constraints,
    SpecialtyName as Phase3SpecialtyLiteral,
)
from intelligent_dispatch_agent import (
    AdditionalResourceRequirements,
    BedType,
    EmergencyCategory,
    PatientDispatchRequest,
    SeverityLevel,
    SeveritySource,
    SpecialtyName,
)
from typing import get_args


def _base_payload(**overrides):
    payload = {
        "patient_id": "PAT-001",
        "emergency_id": "EMG-2025-0001",
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "CLIN-ER-042",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    payload.update(overrides)
    return payload


class TestPatientDispatchRequestSchema(unittest.TestCase):
    # --- Valid cases ---
    def test_01_valid_full_request_and_json_roundtrip(self) -> None:
        req = PatientDispatchRequest.model_validate(
            _base_payload(
                additional_required_specialties=["critical_care", "critical_care"],
                additional_resource_requirements={
                    "min_available_icu_beds": 1,
                    "min_available_ventilators": 1,
                    "requires_emergency_team": True,
                    "min_emergency_doctors": 1,
                    "min_nurses": 2,
                    "operational_notes": "Bariatric stretcher required.",
                    "custom_requirements": {"preferred_region": "Chennai"},
                },
                metadata={"dispatch_channel": "cad_api"},
            )
        )
        self.assertEqual(req.patient_id, "PAT-001")
        self.assertEqual(req.emergency_category, EmergencyCategory.CARDIAC)
        self.assertEqual(req.clinician_confirmed_severity, SeverityLevel.CRITICAL)
        self.assertEqual(req.severity_source, SeveritySource.CLINICIAN_CONFIRMED)
        self.assertFalse(req.llm_determined_severity)
        self.assertFalse(req.llm_diagnosed)
        self.assertEqual(req.required_specialty, SpecialtyName.CARDIOLOGY)
        self.assertEqual(
            req.all_required_specialties,
            [SpecialtyName.CARDIOLOGY, SpecialtyName.CRITICAL_CARE],
        )
        self.assertEqual(req.request_timestamp_utc.tzinfo, timezone.utc)
        self.assertEqual(req.request_timestamp_utc, datetime(2025, 6, 29, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(req.metadata, {"dispatch_channel": "cad_api"})

        # Round-trip JSON validation
        raw = json.dumps(req.model_dump(mode="json"))
        reloaded = PatientDispatchRequest.model_validate_json(raw)
        self.assertEqual(reloaded, req)

    def test_02_valid_offset_timestamp_normalized_to_utc(self) -> None:
        req = PatientDispatchRequest.model_validate(
            _base_payload(request_timestamp_utc="2025-06-30T01:30:00+05:30")
        )
        self.assertEqual(req.request_timestamp_utc.isoformat(), "2025-06-29T20:00:00+00:00")

    def test_03_valid_general_bed_minimal_request_with_defaults(self) -> None:
        req = PatientDispatchRequest.model_validate(
            _base_payload(
                emergency_category="orthopaedic",
                clinician_confirmed_severity="moderate",
                required_specialty="orthopaedics",
                requires_icu=False,
                requires_ventilator=False,
                required_bed_type="general",
            )
        )
        self.assertEqual(req.required_bed_type, BedType.GENERAL)
        self.assertEqual(req.additional_resource_requirements, AdditionalResourceRequirements())
        self.assertTrue(req.is_synthetic)

    def test_04_valid_boundary_coordinates(self) -> None:
        for lat, lon in [(-90.0, -180.0), (90.0, 180.0), (0.0, 0.0)]:
            req = PatientDispatchRequest.model_validate(_base_payload(latitude=lat, longitude=lon))
            self.assertEqual(req.latitude, lat)
            self.assertEqual(req.longitude, lon)

    def test_05_valid_emergency_bed_with_icu_flag(self) -> None:
        req = PatientDispatchRequest.model_validate(
            _base_payload(required_bed_type="emergency", requires_icu=True)
        )
        self.assertEqual(req.required_bed_type, BedType.EMERGENCY)
        self.assertTrue(req.requires_icu)

    def test_06_phase3_contract_alignment_no_invented_fields(self) -> None:
        # Exact specialty set parity with Phase 3 (no invented specialty names).
        phase3_specialties = set(get_args(Phase3SpecialtyLiteral))
        phase4_specialties = {s.value for s in SpecialtyName}
        self.assertEqual(phase4_specialties, phase3_specialties)

        req = PatientDispatchRequest.model_validate(
            _base_payload(
                additional_required_specialties=["neurology"],
                additional_resource_requirements={"requires_emergency_team": True, "min_nurses": 2},
            )
        )
        constraints_dict = req.to_phase3_constraints_dict()
        self.assertEqual(set(constraints_dict.keys()), set(Phase3Constraints.model_fields.keys()))
        p3 = Phase3Constraints.model_validate(constraints_dict)
        self.assertEqual(p3.required_specialties, ["cardiology", "neurology"])
        self.assertEqual(p3.min_available_icu_beds, 1)
        self.assertEqual(p3.min_available_ventilators, 1)
        self.assertEqual(p3.min_emergency_teams, 1)
        self.assertEqual(p3.min_nurses, 2)

    # --- Invalid cases ---
    def test_07_invalid_coordinates_rejected(self) -> None:
        for bad_lat in [-90.0001, 90.0001, math.nan, math.inf, -math.inf]:
            with self.assertRaises(ValidationError):
                PatientDispatchRequest.model_validate(_base_payload(latitude=bad_lat))
        for bad_lon in [-180.0001, 180.0001, math.nan, math.inf, -math.inf]:
            with self.assertRaises(ValidationError):
                PatientDispatchRequest.model_validate(_base_payload(longitude=bad_lon))

    def test_08_missing_or_blank_mandatory_fields_rejected(self) -> None:
        mandatory_keys = [
            "patient_id",
            "emergency_id",
            "latitude",
            "longitude",
            "emergency_category",
            "clinician_confirmed_severity",
            "confirmed_by_clinician_id",
            "required_specialty",
            "required_bed_type",
            "request_timestamp_utc",
        ]
        for key in mandatory_keys:
            data = _base_payload()
            del data[key]
            with self.assertRaises(ValidationError, msg=f"Missing {key} should fail"):
                PatientDispatchRequest.model_validate(data)

        for str_key in ("patient_id", "emergency_id", "confirmed_by_clinician_id"):
            with self.assertRaises(ValidationError):
                PatientDispatchRequest.model_validate(_base_payload(**{str_key: "   "}))

    def test_09_naive_or_invalid_timestamp_rejected(self) -> None:
        for bad_ts in ["2025-06-29 20:00:00", "2025-06-29T20:00:00", "not-a-timestamp"]:
            with self.assertRaises(ValidationError):
                PatientDispatchRequest.model_validate(_base_payload(request_timestamp_utc=bad_ts))

    def test_10_invalid_enums_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(emergency_category="dental"))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(clinician_confirmed_severity="extreme"))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(required_specialty="oncology"))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(required_bed_type="ward"))

    def test_11_llm_diagnosis_or_severity_strictly_blocked(self) -> None:
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(severity_source="llm_inferred"))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(llm_determined_severity=True))
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(llm_diagnosed=True))
        for bad_clinician in ["LLM", "ai", "agent", "Gemini", "gpt", "auto", "unknown"]:
            with self.assertRaises(ValidationError, msg=f"{bad_clinician} must be rejected"):
                PatientDispatchRequest.model_validate(_base_payload(confirmed_by_clinician_id=bad_clinician))

    def test_12_cross_field_conflicts_and_extra_fields_rejected(self) -> None:
        # ICU bed requires requires_icu=True
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(required_bed_type="icu", requires_icu=False))
        # General bed conflicts with requires_icu=True
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(required_bed_type="general", requires_icu=True))
        # Primary specialty duplicated in additional list
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(
                _base_payload(additional_required_specialties=["cardiology"])
            )
        # Negative resource counts rejected
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(
                _base_payload(additional_resource_requirements={"min_nurses": -1})
            )
        # Unexpected top-level field rejected (use metadata for extensions)
        with self.assertRaises(ValidationError):
            PatientDispatchRequest.model_validate(_base_payload(invented_field="nope"))
        # Model is immutable (frozen=True)
        req = PatientDispatchRequest.model_validate(_base_payload())
        with self.assertRaises(ValidationError):
            req.patient_id = "PAT-999"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main(verbosity=2)
