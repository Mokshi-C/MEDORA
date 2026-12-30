"""Unit and integration tests for Phase 4 Step 4.4 (Geographic Distance Engine)."""
from __future__ import annotations

import json
import math
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import HospitalIntelligenceAgent
from intelligent_dispatch_agent.compatibility import evaluate_medical_compatibility
from intelligent_dispatch_agent.distance import (
    DistanceInputMismatchError,
    InvalidCoordinateError,
    calculate_hospital_distances,
    convert_distance,
    haversine_distance_km,
)
from intelligent_dispatch_agent.phase3_bridge import fetch_hospital_intelligence_for_request
from intelligent_dispatch_agent.schemas import PatientDispatchRequest


def _make_request(**overrides) -> PatientDispatchRequest:
    payload = {
        "patient_id": "PAT-301",
        "emergency_id": "EMG-2025-0301",
        "latitude": 13.0827,   # Chennai
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-15",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    payload.update(overrides)
    return PatientDispatchRequest.model_validate(payload)


class TestGeographicDistanceEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.phase3_agent = HospitalIntelligenceAgent()
        cls.cardio_req = _make_request()
        cls.cardio_snapshot = fetch_hospital_intelligence_for_request(
            cls.cardio_req, agent=cls.phase3_agent
        )
        cls.cardio_comp = evaluate_medical_compatibility(cls.cardio_req, cls.cardio_snapshot)

        cls.gen_req = _make_request(
            patient_id="PAT-302",
            emergency_id="EMG-2025-0302",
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
        cls.gen_comp = evaluate_medical_compatibility(cls.gen_req, cls.gen_snapshot)

    def test_01_identical_coordinates_zero_distance(self) -> None:
        self.assertEqual(haversine_distance_km(13.0827, 80.2707, 13.0827, 80.2707), 0.0)
        self.assertEqual(haversine_distance_km(0.0, 0.0, 0.0, 0.0), 0.0)

    def test_02_known_geographic_distance(self) -> None:
        # Chennai (13.0827, 80.2707) to Bengaluru (12.9716, 77.5946) ≈ 290.2 km straight-line
        d_chennai_blr = haversine_distance_km(13.0827, 80.2707, 12.9716, 77.5946)
        self.assertAlmostEqual(d_chennai_blr, 290.2, delta=1.5)

        # New Delhi (28.6139, 77.2090) to Mumbai (19.0760, 72.8777) ≈ 1148 km straight-line
        d_del_bom = haversine_distance_km(28.6139, 77.2090, 19.0760, 72.8777)
        self.assertAlmostEqual(d_del_bom, 1148.0, delta=10.0)

        # 1 degree of latitude ≈ 111.195 km
        self.assertAlmostEqual(haversine_distance_km(0.0, 0.0, 1.0, 0.0), 111.195, delta=0.1)

    def test_03_different_hemispheres_and_antipodes(self) -> None:
        # Northern/Eastern to Southern/Western: Sydney (-33.8688, 151.2093) to New York (40.7128, -74.0060) ≈ 15,989 km
        d_syd_nyc = haversine_distance_km(-33.8688, 151.2093, 40.7128, -74.0060)
        self.assertAlmostEqual(d_syd_nyc, 15989.0, delta=50.0)

        # Crossing antimeridian (±180): (0, 179.5) to (0, -179.5) ≈ 111.195 km
        d_anti = haversine_distance_km(0.0, 179.5, 0.0, -179.5)
        self.assertAlmostEqual(d_anti, 111.195, delta=0.1)

    def test_04_invalid_and_non_finite_patient_coordinates_rejected(self) -> None:
        for bad_lat, bad_lon in [
            (95.0, 80.0),
            (-91.0, 80.0),
            (13.0, 181.0),
            (13.0, -181.0),
            (math.nan, 80.0),
            (13.0, math.inf),
            (-math.inf, 80.0),
        ]:
            tampered_req = self.cardio_req.model_copy(
                update={"latitude": bad_lat, "longitude": bad_lon}
            )
            with self.assertRaises(InvalidCoordinateError):
                calculate_hospital_distances(tampered_req, self.cardio_comp, self.cardio_snapshot)

    def test_05_invalid_missing_and_non_finite_hospital_coordinates_rejected(self) -> None:
        profiles = {
            e.hospital_id: e.profile
            for e in (*self.cardio_snapshot.eligible_hospitals, *self.cardio_snapshot.excluded_hospitals)
        }

        # Missing hospital profile entry
        missing_profiles = dict(profiles)
        del missing_profiles["H001"]
        with self.assertRaises(InvalidCoordinateError):
            calculate_hospital_distances(self.cardio_req, self.cardio_comp, missing_profiles)

        # Missing (None) hospital coordinate
        bad_none = dict(profiles)
        bad_none["H001"] = bad_none["H001"].model_copy(update={"latitude": None})
        with self.assertRaises(InvalidCoordinateError):
            calculate_hospital_distances(self.cardio_req, self.cardio_comp, bad_none)

        # Out-of-range hospital coordinate
        bad_range = dict(profiles)
        bad_range["H001"] = bad_range["H001"].model_copy(update={"longitude": 205.0})
        with self.assertRaises(InvalidCoordinateError):
            calculate_hospital_distances(self.cardio_req, self.cardio_comp, bad_range)

        # Non-finite hospital coordinate
        bad_nan = dict(profiles)
        bad_nan["H001"] = bad_nan["H001"].model_copy(update={"latitude": math.nan})
        with self.assertRaises(InvalidCoordinateError):
            calculate_hospital_distances(self.cardio_req, self.cardio_comp, bad_nan)

    def test_06_multiple_hospitals_and_ineligible_excluded_from_candidates(self) -> None:
        report = calculate_hospital_distances(
            self.cardio_req, self.cardio_comp, self.cardio_snapshot
        )

        self.assertEqual(report.total_hospitals, 50)
        self.assertEqual(report.candidate_hospital_ids, self.cardio_comp.compatible_hospital_ids)
        self.assertEqual(report.ineligible_hospital_ids, self.cardio_comp.ineligible_hospital_ids)
        self.assertTrue(report.is_straight_line_distance)
        self.assertFalse(report.is_road_travel_time)
        self.assertTrue(report.is_synthetic_data)
        self.assertFalse(report.ranking_performed)
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertEqual(report.calculation_method, "haversine_great_circle")

        # Deterministic sort by hospital_id (NO distance ranking performed).
        ids = [r.hospital_id for r in report.results]
        self.assertEqual(ids, sorted(ids))

        # Every ineligible hospital stays in audit output with distance_km=None and not a candidate.
        for r in report.results:
            if r.compatibility_status == "INELIGIBLE":
                self.assertFalse(r.is_dispatch_candidate)
                self.assertIsNone(r.distance_km)
                self.assertEqual(r.distance_status, "SKIPPED_INELIGIBLE")
            else:
                self.assertTrue(r.is_dispatch_candidate)
                self.assertIsNotNone(r.distance_km)
                self.assertGreaterEqual(r.distance_km, 0.0)
                self.assertEqual(r.calculation_method, "haversine_great_circle")

        # Explicitly verify H017, H043, and H001 are not dispatch candidates.
        for hid in ("H001", "H017", "H043"):
            rec = next(r for r in report.results if r.hospital_id == hid)
            self.assertFalse(rec.is_dispatch_candidate)
            self.assertIsNone(rec.distance_km)

        # Warnings explicitly state straight-line (not road travel time) & synthetic coordinates.
        self.assertTrue(any("STRAIGHT_LINE_DISTANCE_ONLY" in w for w in report.distance_warnings))
        self.assertTrue(any("SYNTHETIC_COORDINATES" in w for w in report.distance_warnings))

        # JSON serializable round-trip.
        json.dumps(report.model_dump(mode="json"))

    def test_07_compatible_restricted_hospitals_handled_correctly(self) -> None:
        report = calculate_hospital_distances(self.gen_req, self.gen_comp, self.gen_snapshot)
        self.assertGreater(report.restricted_candidate_count, 0)
        for hid in report.restricted_candidate_hospital_ids:
            rec = next(r for r in report.results if r.hospital_id == hid)
            self.assertEqual(rec.compatibility_status, "COMPATIBLE_RESTRICTED")
            self.assertEqual(rec.distance_status, "CALCULATED_RESTRICTED")
            self.assertTrue(rec.is_dispatch_candidate)
            self.assertIsNotNone(rec.distance_km)
            self.assertGreaterEqual(rec.distance_km, 0.0)

    def test_08_distance_unit_conversion(self) -> None:
        self.assertAlmostEqual(convert_distance(10.0, "km"), 10.0, places=6)
        self.assertAlmostEqual(convert_distance(10.0, "m"), 10000.0, places=6)
        self.assertAlmostEqual(convert_distance(10.0, "miles"), 6.2137119, places=5)
        with self.assertRaises(ValueError):
            convert_distance(-1.0, "km")
        with self.assertRaises(ValueError):
            convert_distance(math.nan, "m")
        with self.assertRaises(ValueError):
            convert_distance(5.0, "furlongs")  # type: ignore[arg-type]

    def test_09_mismatched_inputs_rejected(self) -> None:
        other_req = _make_request(patient_id="PAT-999")
        with self.assertRaises(DistanceInputMismatchError):
            calculate_hospital_distances(other_req, self.cardio_comp, self.cardio_snapshot)


if __name__ == "__main__":
    unittest.main(verbosity=2)
