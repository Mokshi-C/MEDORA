"""Unit and integration tests for Phase 4 Step 4.3 (Medical Compatibility Engine)."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import HospitalIntelligenceAgent
from intelligent_dispatch_agent.compatibility import (
    RequestSnapshotMismatchError,
    StaleCompatibilityDataError,
    evaluate_medical_compatibility,
)
from intelligent_dispatch_agent.phase3_bridge import (
    ExtractedHospitalEntry,
    Phase3HospitalSnapshot,
    fetch_hospital_intelligence_for_request,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest


def _make_request(**overrides) -> PatientDispatchRequest:
    payload = {
        "patient_id": "PAT-201",
        "emergency_id": "EMG-2025-0201",
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-ER-11",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    payload.update(overrides)
    return PatientDispatchRequest.model_validate(payload)


def _clone_entry_with_resource_overrides(
    entry: ExtractedHospitalEntry,
    **obs_overrides,
) -> ExtractedHospitalEntry:
    new_obs = entry.observed_dispatchable_resources.model_copy(update=obs_overrides)
    return entry.model_copy(update={"observed_dispatchable_resources": new_obs})


def _clone_snapshot_with_entry(
    snapshot: Phase3HospitalSnapshot,
    updated_entry: ExtractedHospitalEntry,
) -> Phase3HospitalSnapshot:
    hid = updated_entry.hospital_id
    new_elig = [updated_entry if e.hospital_id == hid else e for e in snapshot.eligible_hospitals]
    new_restr = [updated_entry if e.hospital_id == hid else e for e in snapshot.restricted_hospitals]
    new_unavail = [updated_entry if e.hospital_id == hid else e for e in snapshot.unavailable_hospitals]
    new_excl = [updated_entry if e.hospital_id == hid else e for e in snapshot.excluded_hospitals]
    return snapshot.model_copy(
        update={
            "eligible_hospitals": new_elig,
            "restricted_hospitals": new_restr,
            "unavailable_hospitals": new_unavail,
            "excluded_hospitals": new_excl,
        }
    )


class TestMedicalCompatibilityEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.phase3_agent = HospitalIntelligenceAgent()
        cls.cardio_req = _make_request()
        cls.cardio_snapshot = fetch_hospital_intelligence_for_request(
            cls.cardio_req, agent=cls.phase3_agent
        )
        cls.gen_req = _make_request(
            patient_id="PAT-202",
            emergency_id="EMG-2025-0202",
            emergency_category="general_emergency",
            clinician_confirmed_severity="moderate",
            required_specialty="emergency_care",
            requires_icu=False,
            requires_ventilator=False,
            required_bed_type="general",
        )
        cls.gen_snapshot = fetch_hospital_intelligence_for_request(
            cls.gen_req, agent=cls.phase3_agent
        )

    def _find_first_compatible(self, report) -> str:
        self.assertTrue(len(report.compatible_hospital_ids) > 0, "Expected at least one compatible hospital")
        return report.compatible_hospital_ids[0]

    def test_01_fully_compatible_and_multiple_results_with_provenance_warnings(self) -> None:
        report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)

        # Must match Phase 3 hard eligibility exactly (no weighted overrides).
        self.assertEqual(report.compatible_hospital_ids, self.cardio_snapshot.eligible_hospital_ids)
        self.assertEqual(report.total_evaluated, 50)
        self.assertEqual(report.compatible_count + report.ineligible_count, 50)
        self.assertGreater(report.compatible_count, 0)
        self.assertGreater(report.ineligible_count, 0)

        # Safety & synthetic provenance warnings always present.
        self.assertTrue(report.is_synthetic_data)
        self.assertFalse(report.is_live_hospital_data)
        self.assertFalse(report.forecast_used_for_compatibility)
        self.assertFalse(report.weighted_scoring_used)
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertTrue(any("SYNTHETIC DEMONSTRATION DATA" in w for w in report.synthetic_data_warnings))

        # Every compatible hospital passes every single check.
        comp_id = self._find_first_compatible(report)
        comp_res = next(r for r in report.results if r.hospital_id == comp_id)
        self.assertTrue(comp_res.is_medically_compatible)
        self.assertIn(comp_res.compatibility_status, ("COMPATIBLE", "COMPATIBLE_RESTRICTED"))
        self.assertEqual(comp_res.failed_checks, [])
        self.assertEqual(comp_res.rejection_reasons, [])
        self.assertTrue(len(comp_res.passed_checks) >= 6)
        self.assertTrue(len(comp_res.resource_check_details) >= 6)

        # Serializable JSON output check.
        json.dumps(report.model_dump(mode="json"))

    def test_02_specialty_mismatch_marked_ineligible(self) -> None:
        report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)
        # H001 does not offer cardiology or critical_care.
        h001 = next(r for r in report.results if r.hospital_id == "H001")
        self.assertFalse(h001.is_medically_compatible)
        self.assertEqual(h001.compatibility_status, "INELIGIBLE")
        self.assertIn("MISSING_REQUIRED_SPECIALTY:cardiology", h001.rejection_reasons)
        self.assertIn("specialty_support:cardiology", h001.failed_checks)

    def test_03_hospital_operationally_unavailable_ineligible(self) -> None:
        report = evaluate_medical_compatibility(self.gen_req, self.gen_snapshot)
        for hid in ("H017", "H043"):
            rec = next(r for r in report.results if r.hospital_id == hid)
            self.assertFalse(rec.is_medically_compatible)
            self.assertEqual(rec.compatibility_status, "INELIGIBLE")
            self.assertIn("OPERATING_STATUS_COMPLETELY_UNAVAILABLE", rec.rejection_reasons)
            self.assertNotIn(hid, report.compatible_hospital_ids)

    def test_04_icu_unavailable_marked_ineligible(self) -> None:
        base_report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)
        target_id = self._find_first_compatible(base_report)
        orig_entry = next(e for e in self.cardio_snapshot.eligible_hospitals if e.hospital_id == target_id)
        modified_entry = _clone_entry_with_resource_overrides(orig_entry, available_icu_beds=0)
        mod_snap = _clone_snapshot_with_entry(self.cardio_snapshot, modified_entry)

        report = evaluate_medical_compatibility(self.cardio_req, mod_snap)
        res = next(r for r in report.results if r.hospital_id == target_id)
        self.assertFalse(res.is_medically_compatible)
        self.assertEqual(res.compatibility_status, "INELIGIBLE")
        self.assertTrue(any("ICU_UNAVAILABLE" in reason or "INSUFFICIENT_BED_TYPE:icu" in reason for reason in res.rejection_reasons))

    def test_05_ventilator_unavailable_marked_ineligible(self) -> None:
        base_report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)
        target_id = self._find_first_compatible(base_report)
        orig_entry = next(e for e in self.cardio_snapshot.eligible_hospitals if e.hospital_id == target_id)
        modified_entry = _clone_entry_with_resource_overrides(orig_entry, available_ventilators=0)
        mod_snap = _clone_snapshot_with_entry(self.cardio_snapshot, modified_entry)

        report = evaluate_medical_compatibility(self.cardio_req, mod_snap)
        res = next(r for r in report.results if r.hospital_id == target_id)
        self.assertFalse(res.is_medically_compatible)
        self.assertEqual(res.compatibility_status, "INELIGIBLE")
        self.assertTrue(any("VENTILATOR_UNAVAILABLE" in reason for reason in res.rejection_reasons))

    def test_06_required_specialist_unavailable_marked_ineligible(self) -> None:
        base_report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)
        target_id = self._find_first_compatible(base_report)
        orig_entry = next(e for e in self.cardio_snapshot.eligible_hospitals if e.hospital_id == target_id)
        modified_entry = _clone_entry_with_resource_overrides(orig_entry, cardiologists_on_duty=0)
        mod_snap = _clone_snapshot_with_entry(self.cardio_snapshot, modified_entry)

        report = evaluate_medical_compatibility(self.cardio_req, mod_snap)
        res = next(r for r in report.results if r.hospital_id == target_id)
        self.assertFalse(res.is_medically_compatible)
        self.assertEqual(res.compatibility_status, "INELIGIBLE")
        self.assertIn("NO_REQUIRED_SPECIALTY_RESOURCE:cardiology:cardiologists_on_duty", res.rejection_reasons)

    def test_07_required_bed_unavailable_marked_ineligible(self) -> None:
        base_report = evaluate_medical_compatibility(self.gen_req, self.gen_snapshot)
        target_id = self._find_first_compatible(base_report)
        orig_entry = next(e for e in self.gen_snapshot.eligible_hospitals if e.hospital_id == target_id)
        modified_entry = _clone_entry_with_resource_overrides(orig_entry, available_general_beds=0)
        mod_snap = _clone_snapshot_with_entry(self.gen_snapshot, modified_entry)

        report = evaluate_medical_compatibility(self.gen_req, mod_snap)
        res = next(r for r in report.results if r.hospital_id == target_id)
        self.assertFalse(res.is_medically_compatible)
        self.assertEqual(res.compatibility_status, "INELIGIBLE")
        self.assertTrue(any("INSUFFICIENT_BED_TYPE:general" in r for r in res.rejection_reasons))

    def test_08_missing_or_unverified_resource_never_assumed_available(self) -> None:
        base_report = evaluate_medical_compatibility(self.cardio_req, self.cardio_snapshot)
        target_id = self._find_first_compatible(base_report)
        orig_entry = next(e for e in self.cardio_snapshot.eligible_hospitals if e.hospital_id == target_id)
        # Use model_construct to simulate an upstream missing/None resource field.
        tampered_obs = orig_entry.observed_dispatchable_resources.model_copy(
            update={"available_ventilators": None}
        )
        tampered_entry = orig_entry.model_copy(update={"observed_dispatchable_resources": tampered_obs})
        mod_snap = _clone_snapshot_with_entry(self.cardio_snapshot, tampered_entry)

        report = evaluate_medical_compatibility(self.cardio_req, mod_snap)
        res = next(r for r in report.results if r.hospital_id == target_id)
        self.assertFalse(res.is_medically_compatible)
        self.assertEqual(res.compatibility_status, "INELIGIBLE")
        self.assertIn("MISSING_OR_UNVERIFIED_RESOURCE:available_ventilators", res.rejection_reasons)
        vent_detail = next(d for d in res.resource_check_details if d.check_name == "required_ventilator_availability")
        self.assertEqual(vent_detail.status, "UNKNOWN_OR_MISSING")
        self.assertFalse(vent_detail.passed)

    def test_09_stale_snapshot_and_mismatched_request_rejected(self) -> None:
        # Request 1 hour newer than snapshot -> StaleCompatibilityDataError.
        later_req = _make_request(request_timestamp_utc="2025-06-29T21:00:00Z")
        with self.assertRaises(StaleCompatibilityDataError):
            evaluate_medical_compatibility(later_req, self.cardio_snapshot)

        # Future snapshot relative to request -> StaleCompatibilityDataError.
        earlier_req = _make_request(request_timestamp_utc="2025-06-29T19:00:00Z")
        with self.assertRaises(StaleCompatibilityDataError):
            evaluate_medical_compatibility(earlier_req, self.cardio_snapshot, max_report_age_minutes=120)

        # Stale resource age metadata inside snapshot -> StaleCompatibilityDataError.
        stale_freshness = self.cardio_snapshot.freshness.model_copy(
            update={"max_hospital_resource_age_minutes": 45.0}
        )
        stale_snap = self.cardio_snapshot.model_copy(update={"freshness": stale_freshness})
        with self.assertRaises(StaleCompatibilityDataError):
            evaluate_medical_compatibility(self.cardio_req, stale_snap, max_resource_staleness_minutes=15)

        # Mismatched patient/emergency ID -> RequestSnapshotMismatchError.
        other_req = _make_request(patient_id="PAT-999")
        with self.assertRaises(RequestSnapshotMismatchError):
            evaluate_medical_compatibility(other_req, self.cardio_snapshot)

    def test_10_no_compatible_hospitals_handled_safely(self) -> None:
        impossible_req = _make_request(
            patient_id="PAT-203",
            emergency_id="EMG-2025-0203",
            additional_resource_requirements={"min_available_icu_beds": 999},
        )
        snap = fetch_hospital_intelligence_for_request(impossible_req, agent=self.phase3_agent)
        report = evaluate_medical_compatibility(impossible_req, snap)
        self.assertEqual(report.compatible_count, 0)
        self.assertEqual(report.compatible_hospital_ids, [])
        self.assertEqual(report.ineligible_count, 50)
        self.assertTrue(any("NO_COMPATIBLE_HOSPITALS" in w for w in report.synthetic_data_warnings))

    def test_11_evaluate_only_eligible_subset_option(self) -> None:
        report = evaluate_medical_compatibility(
            self.cardio_req,
            self.cardio_snapshot,
            evaluate_all_snapshot_hospitals=False,
        )
        self.assertEqual(report.total_evaluated, len(self.cardio_snapshot.eligible_hospitals))
        self.assertEqual(report.compatible_count, report.total_evaluated)
        self.assertEqual(report.ineligible_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
