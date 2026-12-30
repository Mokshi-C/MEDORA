"""Unit and integration tests for Phase 4 Step 4.5 (Hospital Ranking Engine)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import HospitalIntelligenceAgent
from intelligent_dispatch_agent.compatibility import evaluate_medical_compatibility
from intelligent_dispatch_agent.distance import calculate_hospital_distances
from intelligent_dispatch_agent.phase3_bridge import (
    ExtractedHospitalEntry,
    Phase3HospitalSnapshot,
    fetch_hospital_intelligence_for_request,
)
from intelligent_dispatch_agent.ranking import (
    RankingInputMismatchError,
    RankingWeights,
    StaleRankingDataError,
    rank_compatible_hospitals,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest


def _make_request(**overrides) -> PatientDispatchRequest:
    payload = {
        "patient_id": "PAT-401",
        "emergency_id": "EMG-2025-0401",
        "latitude": 13.0827,   # Chennai
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-22",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    payload.update(overrides)
    return PatientDispatchRequest.model_validate(payload)


def _clone_snapshot_entry(
    snapshot: Phase3HospitalSnapshot,
    updated_entry: ExtractedHospitalEntry,
) -> Phase3HospitalSnapshot:
    hid = updated_entry.hospital_id
    return snapshot.model_copy(
        update={
            "eligible_hospitals": [updated_entry if e.hospital_id == hid else e for e in snapshot.eligible_hospitals],
            "restricted_hospitals": [updated_entry if e.hospital_id == hid else e for e in snapshot.restricted_hospitals],
            "unavailable_hospitals": [updated_entry if e.hospital_id == hid else e for e in snapshot.unavailable_hospitals],
            "excluded_hospitals": [updated_entry if e.hospital_id == hid else e for e in snapshot.excluded_hospitals],
        }
    )


class TestHospitalRankingEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.phase3_agent = HospitalIntelligenceAgent()
        cls.cardio_req = _make_request()
        cls.cardio_snap = fetch_hospital_intelligence_for_request(
            cls.cardio_req, agent=cls.phase3_agent
        )
        cls.cardio_comp = evaluate_medical_compatibility(cls.cardio_req, cls.cardio_snap)
        cls.cardio_dist = calculate_hospital_distances(
            cls.cardio_req, cls.cardio_comp, cls.cardio_snap
        )

        cls.gen_req = _make_request(
            patient_id="PAT-402",
            emergency_id="EMG-2025-0402",
            emergency_category="general_emergency",
            clinician_confirmed_severity="moderate",
            required_specialty="emergency_care",
            requires_icu=False,
            requires_ventilator=False,
            required_bed_type="general",
        )
        cls.gen_snap = fetch_hospital_intelligence_for_request(
            cls.gen_req, agent=cls.phase3_agent
        )
        cls.gen_comp = evaluate_medical_compatibility(cls.gen_req, cls.gen_snap)
        cls.gen_dist = calculate_hospital_distances(cls.gen_req, cls.gen_comp, cls.gen_snap)

    def test_01_valid_ranking_output_structure_and_hard_gate(self) -> None:
        report = rank_compatible_hospitals(
            self.cardio_req, self.cardio_comp, self.cardio_dist, self.cardio_snap
        )
        self.assertEqual(report.ranking_status, "RANKED")
        self.assertEqual(report.total_evaluated, 50)
        self.assertEqual(report.ranked_count, self.cardio_comp.compatible_count)
        self.assertEqual(report.excluded_count, self.cardio_comp.ineligible_count)
        self.assertEqual(set(report.ranked_hospital_ids), set(self.cardio_comp.compatible_hospital_ids))
        self.assertTrue(report.medical_compatibility_as_hard_gate)
        self.assertFalse(report.forecast_used_for_ranking)
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertTrue(report.is_straight_line_distance)
        self.assertFalse(report.travel_time_used)

        # Ineligible & unavailable hospitals must never appear in ranking.
        for hid in ("H001", "H017", "H043"):
            self.assertNotIn(hid, report.ranked_hospital_ids)

        # Ranks are strictly contiguous 1..N and scores are non-increasing in [0, 1].
        self.assertEqual([r.rank for r in report.ranked_hospitals], list(range(1, report.ranked_count + 1)))
        scores = [r.total_score for r in report.ranked_hospitals]
        self.assertEqual(scores, sorted(scores, reverse=True))
        for r in report.ranked_hospitals:
            self.assertGreaterEqual(r.total_score, 0.0)
            self.assertLessEqual(r.total_score, 1.0)
            self.assertGreaterEqual(r.resource_score, 0.0)
            self.assertLessEqual(r.resource_score, 1.0)
            self.assertGreaterEqual(r.distance_score, 0.0)
            self.assertLessEqual(r.distance_score, 1.0)
            self.assertIn("total_score=", r.ranking_explanation)
            self.assertTrue(len(r.warnings) >= 1)

        # JSON serializable check.
        json.dumps(report.model_dump(mode="json"))

    def test_02_weights_validation(self) -> None:
        with self.assertRaises(ValidationError):
            RankingWeights(distance_weight=0.5, resource_weight=0.5, operational_status_weight=0.5)
        with self.assertRaises(ValidationError):
            RankingWeights(distance_weight=-0.1, resource_weight=0.6, operational_status_weight=0.5)
        w = RankingWeights(distance_weight=0.5, resource_weight=0.3, operational_status_weight=0.2)
        self.assertAlmostEqual(w.distance_weight + w.resource_weight + w.operational_status_weight, 1.0)

    def test_03_restricted_hospital_ranks_below_equivalent_unrestricted_and_keeps_warning(self) -> None:
        # Take one unrestricted and one restricted compatible hospital from gen_snap,
        # equalize their distances and resource counts, and verify Operational outranks Temporarily Limited!
        unrest = next(e for e in self.gen_snap.eligible_hospitals if not e.is_restricted)
        restr = next(e for e in self.gen_snap.eligible_hospitals if e.is_restricted)

        # Make both have identical observed bed/staff counts for fair comparison.
        equal_obs_fields = {
            "available_general_beds": 10,
            "available_icu_beds": 3,
            "available_emergency_beds": 3,
            "available_ventilators": 0,
            "emergency_doctors_on_duty": 2,
            "nurses_on_duty": 5,
            "emergency_teams_available": 1,
        }
        unrest_eq = unrest.model_copy(
            update={"observed_dispatchable_resources": unrest.observed_dispatchable_resources.model_copy(update=equal_obs_fields)}
        )
        restr_eq = restr.model_copy(
            update={"observed_dispatchable_resources": restr.observed_dispatchable_resources.model_copy(update=equal_obs_fields)}
        )
        snap_mod = _clone_snapshot_entry(_clone_snapshot_entry(self.gen_snap, unrest_eq), restr_eq)

        # Give both exact same distance_km in a cloned distance report.
        dist_results = []
        for d in self.gen_dist.results:
            if d.hospital_id in (unrest.hospital_id, restr.hospital_id):
                dist_results.append(d.model_copy(update={"distance_km": 20.0}))
            else:
                dist_results.append(d)
        dist_mod = self.gen_dist.model_copy(update={"results": dist_results})

        report = rank_compatible_hospitals(self.gen_req, self.gen_comp, dist_mod, snap_mod)
        r_unrest = next(r for r in report.ranked_hospitals if r.hospital_id == unrest.hospital_id)
        r_restr = next(r for r in report.ranked_hospitals if r.hospital_id == restr.hospital_id)

        self.assertLess(r_unrest.rank, r_restr.rank)
        self.assertGreater(r_unrest.total_score, r_restr.total_score)
        self.assertEqual(r_unrest.operational_status_score, 1.0)
        self.assertEqual(r_restr.operational_status_score, 0.5)
        self.assertTrue(any("TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP" in w for w in r_restr.warnings))

    def test_04_missing_or_stale_resource_disqualifies_hospital(self) -> None:
        base = rank_compatible_hospitals(
            self.cardio_req, self.cardio_comp, self.cardio_dist, self.cardio_snap
        )
        target_id = base.ranked_hospital_ids[0]
        orig_entry = next(e for e in self.cardio_snap.eligible_hospitals if e.hospital_id == target_id)
        tampered_obs = orig_entry.observed_dispatchable_resources.model_copy(
            update={"available_icu_beds": None}
        )
        tampered_snap = _clone_snapshot_entry(
            self.cardio_snap,
            orig_entry.model_copy(update={"observed_dispatchable_resources": tampered_obs}),
        )

        report = rank_compatible_hospitals(
            self.cardio_req, self.cardio_comp, self.cardio_dist, tampered_snap
        )
        self.assertNotIn(target_id, report.ranked_hospital_ids)
        excl = next(e for e in report.excluded_from_ranking if e.hospital_id == target_id)
        self.assertIn("MISSING_OR_INVALID_RESOURCE:available_icu_beds", excl.reasons)

    def test_05_stale_snapshot_and_mismatched_inputs_rejected(self) -> None:
        later_req = _make_request(request_timestamp_utc="2025-06-29T21:00:00Z")
        with self.assertRaises(StaleRankingDataError):
            rank_compatible_hospitals(later_req, self.cardio_comp, self.cardio_dist, self.cardio_snap)

        other_req = _make_request(patient_id="PAT-999")
        with self.assertRaises(RankingInputMismatchError):
            rank_compatible_hospitals(other_req, self.cardio_comp, self.cardio_dist, self.cardio_snap)

    def test_06_no_suitable_hospital_returns_empty_ranked_list_safely(self) -> None:
        impossible_req = _make_request(
            patient_id="PAT-403",
            emergency_id="EMG-2025-0403",
            additional_resource_requirements={"min_available_icu_beds": 999},
        )
        snap = fetch_hospital_intelligence_for_request(impossible_req, agent=self.phase3_agent)
        comp = evaluate_medical_compatibility(impossible_req, snap)
        dist = calculate_hospital_distances(impossible_req, comp, snap)
        report = rank_compatible_hospitals(impossible_req, comp, dist, snap)

        self.assertEqual(report.ranking_status, "NO_SUITABLE_HOSPITALS")
        self.assertEqual(report.ranked_count, 0)
        self.assertEqual(report.ranked_hospitals, [])
        self.assertEqual(report.ranked_hospital_ids, [])
        self.assertEqual(report.excluded_count, 50)
        self.assertTrue(any("NO_SUITABLE_HOSPITALS" in w for w in report.warnings))

    def test_07_unverified_travel_time_ignored_verified_travel_time_used(self) -> None:
        cands = self.cardio_comp.compatible_hospital_ids
        fake_tt = {hid: float(i * 5 + 5) for i, hid in enumerate(cands)}

        # Unverified -> MUST be ignored with warning, straight-line kept True.
        unver = rank_compatible_hospitals(
            self.cardio_req,
            self.cardio_comp,
            self.cardio_dist,
            self.cardio_snap,
            travel_time_minutes_by_hospital=fake_tt,
            travel_time_verified_road_network=False,
        )
        self.assertFalse(unver.travel_time_used)
        self.assertTrue(unver.is_straight_line_distance)
        self.assertTrue(any("UNVERIFIED_TRAVEL_TIME_IGNORED" in w for w in unver.warnings))

        # Verified road-network travel time -> MUST be used.
        ver = rank_compatible_hospitals(
            self.cardio_req,
            self.cardio_comp,
            self.cardio_dist,
            self.cardio_snap,
            travel_time_minutes_by_hospital=fake_tt,
            travel_time_verified_road_network=True,
        )
        self.assertTrue(ver.travel_time_used)
        self.assertFalse(ver.is_straight_line_distance)
        for r in ver.ranked_hospitals:
            self.assertEqual(r.travel_time_minutes, fake_tt[r.hospital_id])
            self.assertTrue(r.travel_time_used)
            self.assertFalse(r.is_straight_line_distance)

    def test_08_forecast_ignored_for_ranking(self) -> None:
        base = rank_compatible_hospitals(
            self.cardio_req, self.cardio_comp, self.cardio_dist, self.cardio_snap
        )
        target_id = base.ranked_hospital_ids[0]
        orig_entry = next(e for e in self.cardio_snap.eligible_hospitals if e.hospital_id == target_id)
        # Drastically alter forecast occupancy — ranking MUST remain identical!
        corrupt_fc = orig_entry.forecast_t_plus_3h.model_copy(
            update={"predicted_occupied_general_beds_raw": 999.0, "predicted_occupied_icu_beds_raw": 999.0}
        )
        mod_snap = _clone_snapshot_entry(
            self.cardio_snap,
            orig_entry.model_copy(update={"forecast_t_plus_3h": corrupt_fc}),
        )
        after = rank_compatible_hospitals(
            self.cardio_req, self.cardio_comp, self.cardio_dist, mod_snap
        )
        self.assertEqual(base.ranked_hospitals, after.ranked_hospitals)


if __name__ == "__main__":
    unittest.main(verbosity=2)
