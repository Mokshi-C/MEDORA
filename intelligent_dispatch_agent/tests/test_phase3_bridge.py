"""Unit and integration tests for Phase 4 Step 4.2 (Phase 3 Bridge)."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.schemas import DispatchRequestConstraints as Phase3Constraints
from intelligent_dispatch_agent.phase3_bridge import (
    InvalidHospitalReportError,
    Phase3IntegrationError,
    StaleHospitalReportError,
    consume_phase3_report,
    convert_request_to_phase3_constraints,
    fetch_hospital_intelligence_for_request,
    load_and_validate_phase3_report,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"


def _make_request(**overrides) -> PatientDispatchRequest:
    payload = {
        "patient_id": "PAT-101",
        "emergency_id": "EMG-2025-0101",
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-07",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    payload.update(overrides)
    return PatientDispatchRequest.model_validate(payload)


class TestPhase3Bridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_report_dict = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        cls.phase3_agent = HospitalIntelligenceAgent()

    def test_01_valid_patient_request_conversion_and_schema_parity(self) -> None:
        req = _make_request(
            additional_required_specialties=["neurology"],
            additional_resource_requirements={
                "requires_emergency_team": True,
                "min_emergency_doctors": 1,
                "min_nurses": 2,
            },
        )
        constraints = convert_request_to_phase3_constraints(req)
        self.assertIsInstance(constraints, Phase3Constraints)
        self.assertEqual(constraints.model_dump(), req.to_phase3_constraints_dict())
        self.assertEqual(constraints.required_specialties, ["cardiology", "neurology"])
        self.assertTrue(constraints.requires_icu)
        self.assertTrue(constraints.requires_ventilator)
        self.assertTrue(constraints.requires_emergency_team)
        self.assertEqual(constraints.min_available_icu_beds, 1)
        self.assertEqual(constraints.min_available_ventilators, 1)
        self.assertEqual(constraints.min_emergency_teams, 1)

        with self.assertRaises(TypeError):
            convert_request_to_phase3_constraints({"not": "a model"})  # type: ignore[arg-type]

    def test_02_valid_phase3_report_loading_from_path_str_dict(self) -> None:
        r_path = load_and_validate_phase3_report(REPORT_JSON_PATH)
        r_dict = load_and_validate_phase3_report(self.raw_report_dict)
        r_str = load_and_validate_phase3_report(json.dumps(self.raw_report_dict))
        self.assertEqual(len(r_path.hospitals), 50)
        self.assertEqual(r_path.as_of_timestamp_utc, r_dict.as_of_timestamp_utc)
        self.assertEqual(r_path.summary, r_str.summary)

    def test_03_missing_hospital_information_rejected(self) -> None:
        missing_dict = copy.deepcopy(self.raw_report_dict)
        missing_dict["hospitals"] = missing_dict["hospitals"][:-1]  # 49 hospitals instead of 50
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(missing_dict)

        # Duplicate hospital instead of missing count
        dup_dict = copy.deepcopy(self.raw_report_dict)
        dup_dict["hospitals"][-1] = copy.deepcopy(dup_dict["hospitals"][0])
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(dup_dict)

        # Non-existent file path
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(PROJECT_ROOT / "does_not_exist_report.json")

    def test_04_invalid_report_structure_rejected(self) -> None:
        # Malformed JSON string
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report("{bad json")

        # Unknown/invented extra field rejected by Phase 3 schema (extra='forbid')
        extra_field = copy.deepcopy(self.raw_report_dict)
        extra_field["invented_phase4_field"] = "should fail"
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(extra_field)

        # Tampered provenance (claiming live hospital data)
        live_claim = copy.deepcopy(self.raw_report_dict)
        live_claim["data_provenance"]["is_live_hospital_data"] = True
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(live_claim)

        # Tampered summary count mismatch
        bad_summary = copy.deepcopy(self.raw_report_dict)
        bad_summary["summary"]["total_hospitals"] = 49
        with self.assertRaises(InvalidHospitalReportError):
            load_and_validate_phase3_report(bad_summary)

        # Unfiltered report rejected when require_constraints_match=True
        req = _make_request()
        with self.assertRaises(InvalidHospitalReportError):
            consume_phase3_report(
                REPORT_JSON_PATH,
                req,
                require_constraints_match=True,
            )

    def test_05_stale_and_future_hospital_reports_rejected(self) -> None:
        # Request 2 hours later than the historical report (20:00Z -> 22:00Z)
        stale_req = _make_request(request_timestamp_utc="2025-06-29T22:00:00Z")
        with self.assertRaises(StaleHospitalReportError):
            consume_phase3_report(
                REPORT_JSON_PATH,
                stale_req,
                max_report_age_minutes=0,
                require_constraints_match=False,
            )

        # Request 1 hour earlier than the report (future report leakage!)
        future_req = _make_request(request_timestamp_utc="2025-06-29T19:00:00Z")
        with self.assertRaises(StaleHospitalReportError):
            consume_phase3_report(
                REPORT_JSON_PATH,
                future_req,
                max_report_age_minutes=120,
                require_constraints_match=False,
            )

        # Per-hospital stale resource timestamp inside an otherwise fresh report
        stale_hosp = copy.deepcopy(self.raw_report_dict)
        stale_ts = (
            datetime(2025, 6, 29, 18, 0, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        )
        stale_hosp["hospitals"][0]["observed_dispatchable_resources"]["resource_timestamp_utc"] = stale_ts
        stale_hosp["hospitals"][0]["observed_dispatchable_resources"]["resource_age_minutes"] = 120.0
        fresh_req = _make_request(request_timestamp_utc="2025-06-29T20:00:00Z")
        with self.assertRaises(StaleHospitalReportError):
            consume_phase3_report(
                stale_hosp,
                fresh_req,
                max_report_age_minutes=0,
                max_resource_staleness_minutes=30,
                require_constraints_match=False,
            )

    def test_06_live_bridge_unavailable_exclusion_and_restricted_tracking(self) -> None:
        req = _make_request(
            emergency_category="general_emergency",
            clinician_confirmed_severity="low",
            required_specialty="emergency_care",
            requires_icu=False,
            requires_ventilator=False,
            required_bed_type="general",
        )
        snapshot = fetch_hospital_intelligence_for_request(req, agent=self.phase3_agent)

        self.assertEqual(snapshot.total_hospitals, 50)
        self.assertTrue(snapshot.constraints_matched_in_report)
        self.assertFalse(snapshot.automatic_dispatch_performed)
        self.assertFalse(snapshot.forecast_used_as_confirmed_availability)
        self.assertTrue(snapshot.provenance.is_synthetic)
        self.assertFalse(snapshot.provenance.is_live_hospital_data)
        self.assertEqual(snapshot.freshness.report_age_minutes, 0.0)

        # H017 and H043 MUST be in unavailable & excluded, NEVER in eligible.
        self.assertEqual(set(snapshot.unavailable_hospital_ids), {"H017", "H043"})
        for hid in ("H017", "H043"):
            self.assertNotIn(hid, snapshot.eligible_hospital_ids)
            self.assertIn(hid, snapshot.excluded_hospital_ids)

        # Restricted hospitals stay strictly capped at <= 0.50.
        for rec in snapshot.restricted_hospitals:
            self.assertEqual(rec.dispatch_assessment.operating_status, "Temporarily Limited")
            self.assertLessEqual(rec.dispatch_assessment.dispatch_capacity_factor, 0.50)
            self.assertIn(rec.hospital_id, snapshot.eligible_hospital_ids)

        # Forecast vs. observed separation preserved on every extracted entry.
        for rec in snapshot.eligible_hospitals:
            self.assertFalse(rec.observed_dispatchable_resources.is_forecast)
            self.assertFalse(rec.observed_dispatchable_resources.is_confirmed_live_availability)
            self.assertTrue(rec.forecast_t_plus_3h.is_forecast)
            self.assertFalse(rec.forecast_t_plus_3h.is_confirmed_availability)

    def test_07_specialty_mismatch_excluded_via_live_bridge_and_unfiltered_report(self) -> None:
        req = _make_request(
            required_specialty="cardiology",
            additional_required_specialties=["neurology"],
            requires_icu=True,
            requires_ventilator=True,
            required_bed_type="icu",
        )
        live_snap = fetch_hospital_intelligence_for_request(req, agent=self.phase3_agent)
        unfiltered_snap = consume_phase3_report(
            REPORT_JSON_PATH,
            req,
            max_report_age_minutes=0,
            max_resource_staleness_minutes=0,
            require_constraints_match=False,
        )

        # Defensive bridge filtering on unfiltered report MUST agree with Phase 3's live engine!
        self.assertEqual(live_snap.eligible_hospital_ids, unfiltered_snap.eligible_hospital_ids)
        self.assertEqual(live_snap.excluded_hospital_ids, unfiltered_snap.excluded_hospital_ids)
        self.assertEqual(live_snap.unavailable_hospital_ids, unfiltered_snap.unavailable_hospital_ids)

        for entry in live_snap.eligible_hospitals:
            self.assertTrue(entry.profile.specialties.offers_cardiology)
            self.assertTrue(entry.profile.specialties.offers_neurology)
            self.assertTrue(entry.profile.specialties.offers_critical_care)
            self.assertGreater(entry.observed_dispatchable_resources.cardiologists_on_duty, 0)
            self.assertGreater(entry.observed_dispatchable_resources.neurologists_on_duty, 0)

        # Verify H001 (offers neither cardiology nor neurology) is excluded with exact reason.
        h001 = next(e for e in live_snap.excluded_hospitals if e.hospital_id == "H001")
        self.assertFalse(h001.is_eligible_for_request)
        self.assertIn("MISSING_REQUIRED_SPECIALTY:cardiology", h001.bridge_exclusion_reasons)
        self.assertIn("MISSING_REQUIRED_SPECIALTY:neurology", h001.bridge_exclusion_reasons)

    def test_08_resource_requirement_mismatch_excluded(self) -> None:
        # Unreachable minimum resource count excludes every hospital safely.
        req = _make_request(
            emergency_category="trauma",
            clinician_confirmed_severity="high",
            required_specialty="trauma_care",
            requires_icu=False,
            requires_ventilator=False,
            required_bed_type="emergency",
            additional_resource_requirements={
                "min_available_emergency_beds": 999,
            },
        )
        snapshot = fetch_hospital_intelligence_for_request(req, agent=self.phase3_agent)
        self.assertEqual(snapshot.eligible_hospital_ids, [])
        self.assertEqual(len(snapshot.excluded_hospitals), 50)
        for entry in snapshot.excluded_hospitals:
            if not entry.is_unavailable:
                self.assertTrue(
                    any("INSUFFICIENT_RESOURCE:available_emergency_beds:" in r for r in entry.bridge_exclusion_reasons),
                    f"Missing resource exclusion reason for {entry.hospital_id}: {entry.bridge_exclusion_reasons}",
                )

    def test_09_live_bridge_rejects_post_dataset_timestamp(self) -> None:
        future_req = _make_request(request_timestamp_utc="2025-07-10T00:00:00Z")
        with self.assertRaises(Phase3IntegrationError):
            fetch_hospital_intelligence_for_request(future_req, agent=self.phase3_agent)


if __name__ == "__main__":
    unittest.main(verbosity=2)
