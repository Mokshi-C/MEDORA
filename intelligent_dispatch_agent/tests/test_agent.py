"""End-to-end tests for Phase 4 Step 4.6 (Intelligent Dispatch Recommendation Agent)."""
from __future__ import annotations

import copy
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import HospitalIntelligenceAgent
from intelligent_dispatch_agent.agent import (
    DispatchRecommendationReport,
    DuplicateEmergencyRequestError,
    IntelligentDispatchAgent,
)
from intelligent_dispatch_agent.ranking import RankingError

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"


def _payload(**overrides):
    data = {
        "patient_id": "PAT-501",
        "emergency_id": "EMG-2025-0501",
        "latitude": 13.0827,  # Chennai
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-99",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


class TestIntelligentDispatchAgent(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.phase3_agent = HospitalIntelligenceAgent()
        cls.raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))

    def _new_agent(self, **kwargs) -> IntelligentDispatchAgent:
        return IntelligentDispatchAgent(phase3_agent=self.phase3_agent, **kwargs)

    def test_01_successful_recommendation_alternatives_audit_and_no_auto_dispatch(self) -> None:
        agent = self._new_agent(max_alternatives=3)
        rec = agent.recommend_dispatch(_payload())

        self.assertIn(rec.dispatch_status, ("RECOMMENDED", "RECOMMENDED_RESTRICTED"))
        self.assertIsNotNone(rec.recommended_hospital)
        assert rec.recommended_hospital is not None
        self.assertEqual(rec.recommended_hospital.rank, 1)
        self.assertEqual(rec.recommended_hospital.hospital_id, rec.ranked_hospitals[0].hospital_id)

        # Alternatives are ranks 2..4 (up to max_alternatives).
        expected_alts = min(3, len(rec.ranked_hospitals) - 1)
        self.assertEqual(len(rec.alternative_hospitals), expected_alts)
        self.assertEqual(
            [h.hospital_id for h in rec.alternative_hospitals],
            [h.hospital_id for h in rec.ranked_hospitals[1 : 1 + expected_alts]],
        )

        # Human-approval and anti-auto-dispatch invariants.
        self.assertFalse(rec.automatic_dispatch_performed)
        self.assertTrue(rec.requires_human_approval)
        self.assertFalse(rec.bed_reserved)
        self.assertFalse(rec.ambulance_dispatched)
        self.assertTrue(rec.is_synthetic_data)
        self.assertFalse(rec.is_live_hospital_data)
        self.assertFalse(rec.forecast_used_for_availability)

        # Audit trail fully preserved.
        self.assertIsNotNone(rec.audit_trail)
        assert rec.audit_trail is not None
        self.assertIsNotNone(rec.audit_trail.compatibility_report)
        self.assertIsNotNone(rec.audit_trail.distance_report)
        self.assertIsNotNone(rec.audit_trail.ranking_report)
        self.assertTrue(len(rec.rejected_hospitals) > 0)
        self.assertEqual(len(rec.rejected_hospitals), len(rec.rejection_reasons))
        self.assertIn("H017", rec.rejection_reasons)
        self.assertIn("H043", rec.rejection_reasons)
        self.assertIn("H001", rec.rejection_reasons)  # Missing cardiology
        self.assertIn("MISSING_REQUIRED_SPECIALTY:cardiology", rec.rejection_reasons["H001"])

        # JSON round-trip validation.
        raw = json.dumps(rec.model_dump(mode="json"))
        parsed = DispatchRecommendationReport.model_validate_json(raw)
        self.assertEqual(parsed.recommended_hospital.hospital_id, rec.recommended_hospital.hospital_id)

    def test_02_no_suitable_hospital_triggers_escalation_never_forces(self) -> None:
        agent = self._new_agent()
        rec = agent.recommend_dispatch(
            _payload(
                emergency_id="EMG-2025-0502",
                additional_resource_requirements={"min_available_icu_beds": 999},
            )
        )
        self.assertEqual(rec.dispatch_status, "NO_SUITABLE_HOSPITAL")
        self.assertIsNone(rec.recommended_hospital)
        self.assertEqual(rec.alternative_hospitals, [])
        self.assertEqual(rec.ranked_hospitals, [])
        self.assertTrue(rec.escalation_required)
        self.assertIsNotNone(rec.escalation_recommendation)
        self.assertEqual(len(rec.rejected_hospitals), 50)
        self.assertFalse(rec.automatic_dispatch_performed)
        self.assertTrue(rec.requires_human_approval)

    def test_03_stale_report_rejected_and_escalated(self) -> None:
        agent = self._new_agent()
        rec = agent.recommend_dispatch(
            _payload(
                emergency_id="EMG-2025-0503",
                request_timestamp_utc="2025-06-29T22:00:00Z",  # 2h newer than REPORT_JSON_PATH
            ),
            report_source=REPORT_JSON_PATH,
        )
        self.assertEqual(rec.dispatch_status, "DATA_STALE_ESCALATED")
        self.assertIsNone(rec.recommended_hospital)
        self.assertTrue(rec.escalation_required)
        self.assertFalse(rec.automatic_dispatch_performed)

    def test_04_invalid_patient_request_handled_safely(self) -> None:
        agent = self._new_agent()
        rec = agent.recommend_dispatch(
            _payload(
                emergency_id="EMG-2025-0504",
                confirmed_by_clinician_id="LLM",  # Blocked!
            )
        )
        self.assertEqual(rec.dispatch_status, "INVALID_REQUEST")
        self.assertIsNone(rec.recommended_hospital)
        self.assertTrue(rec.escalation_required)
        self.assertTrue(rec.requires_human_approval)

    def test_05_missing_hospital_coordinates_escalates(self) -> None:
        bad_report = copy.deepcopy(self.raw_report)
        bad_report["hospitals"][0]["profile"]["latitude"] = math.nan
        agent = self._new_agent()
        rec = agent.recommend_dispatch(
            _payload(emergency_id="EMG-2025-0505"),
            report_source=bad_report,
        )
        # Either invalid report (DATA_STALE_ESCALATED) or invalid coords escalation; never recommends!
        self.assertIn(rec.dispatch_status, ("INVALID_COORDINATES_ESCALATED", "DATA_STALE_ESCALATED"))
        self.assertIsNone(rec.recommended_hospital)
        self.assertTrue(rec.escalation_required)

        from intelligent_dispatch_agent.distance import InvalidCoordinateError
        with patch(
            "intelligent_dispatch_agent.agent.calculate_hospital_distances",
            side_effect=InvalidCoordinateError("Missing coordinate for H001"),
        ):
            rec2 = agent.recommend_dispatch(_payload(emergency_id="EMG-2025-0505B"))
        self.assertEqual(rec2.dispatch_status, "INVALID_COORDINATES_ESCALATED")
        self.assertIsNone(rec2.recommended_hospital)
        self.assertTrue(rec2.escalation_required)

    def test_06_duplicate_emergency_request_rejected(self) -> None:
        agent = self._new_agent()
        first = agent.recommend_dispatch(_payload(emergency_id="EMG-2025-0506"))
        self.assertIn(first.dispatch_status, ("RECOMMENDED", "RECOMMENDED_RESTRICTED"))

        dup = agent.recommend_dispatch(_payload(emergency_id="EMG-2025-0506"))
        self.assertEqual(dup.dispatch_status, "DUPLICATE_REQUEST_REJECTED")
        self.assertIsNone(dup.recommended_hospital)
        self.assertTrue(dup.escalation_required)

        with self.assertRaises(DuplicateEmergencyRequestError):
            agent.recommend_dispatch(_payload(emergency_id="EMG-2025-0506"), raise_on_error=True)

    def test_07_restricted_hospital_top_choice_preserves_warnings_and_escalation(self) -> None:
        # Force only a Temporarily Limited hospital (H001) to be compatible by using a report
        # where all other hospitals have zero available general beds.
        mod_report = copy.deepcopy(self.raw_report)
        for h in mod_report["hospitals"]:
            if h["profile"]["hospital_id"] != "H001":
                h["observed_dispatchable_resources"]["available_general_beds"] = 0
        req = _payload(
            emergency_id="EMG-2025-0507",
            emergency_category="trauma",
            clinician_confirmed_severity="moderate",
            required_specialty="trauma_care",
            requires_icu=False,
            requires_ventilator=False,
            required_bed_type="general",
        )
        agent = self._new_agent()
        rec = agent.recommend_dispatch(req, report_source=mod_report)
        self.assertEqual(rec.dispatch_status, "RECOMMENDED_RESTRICTED")
        assert rec.recommended_hospital is not None
        self.assertEqual(rec.recommended_hospital.hospital_id, "H001")
        self.assertEqual(rec.recommended_hospital.compatibility_status, "COMPATIBLE_RESTRICTED")
        self.assertTrue(rec.escalation_required)
        self.assertTrue(any("TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP" in w for w in rec.warnings))

    def test_08_ranking_failure_escalates_safely_preserving_compatibility_audit(self) -> None:
        agent = self._new_agent()
        with patch(
            "intelligent_dispatch_agent.agent.rank_compatible_hospitals",
            side_effect=RankingError("simulated ranking failure"),
        ):
            rec = agent.recommend_dispatch(_payload(emergency_id="EMG-2025-0508"))
        self.assertEqual(rec.dispatch_status, "RANKING_FAILED_ESCALATED")
        self.assertIsNone(rec.recommended_hospital)
        self.assertTrue(rec.escalation_required)
        assert rec.audit_trail is not None
        self.assertIsNotNone(rec.audit_trail.compatibility_report)

    def test_09_cli_end_to_end_json_input_and_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "patient_request.json"
            out_path = Path(tmp) / "dispatch_recommendation.json"
            req_path.write_text(json.dumps(_payload(emergency_id="EMG-2025-0509")), encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "intelligent_dispatch_agent.cli",
                    "--request",
                    str(req_path),
                    "--report",
                    str(REPORT_JSON_PATH),
                    "--output",
                    str(out_path),
                    "--print-summary",
                ],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"CLI failed: {proc.stderr}")
            self.assertTrue(out_path.is_file())
            parsed = DispatchRecommendationReport.model_validate_json(
                out_path.read_text(encoding="utf-8")
            )
            self.assertEqual(parsed.emergency_id, "EMG-2025-0509")
            self.assertIn(parsed.dispatch_status, ("RECOMMENDED", "RECOMMENDED_RESTRICTED"))
            self.assertFalse(parsed.automatic_dispatch_performed)
            self.assertTrue(parsed.requires_human_approval)


if __name__ == "__main__":
    unittest.main(verbosity=2)
