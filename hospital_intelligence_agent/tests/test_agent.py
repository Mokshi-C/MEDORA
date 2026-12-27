"""Comprehensive test suite for the MediFlow Phase 3 Hospital Intelligence Agent."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent import (
    DataIntegrityError,
    DispatchAssessment,
    DispatchRequestConstraints,
    EXPECTED_FEATURES,
    HospitalIntelligenceAgent,
    HospitalIntelligenceReport,
    InvalidTimestampError,
    MissingResourceDataError,
    ModelArtifactError,
    ModelRegistry,
    StaleResourceDataError,
    run_hospital_intelligence_node,
)
from hospital_intelligence_agent.config import (
    ALLOCATABLE_RESOURCE_COLUMNS,
    DEFAULT_DATASETS_DIR,
    DEFAULT_MODELS_DIR,
    DEFAULT_OUTPUT_ROOT,
    MODEL_FILENAMES,
)
from hospital_intelligence_agent.data_loader import CutoffSlice, LoadedDatasets, load_datasets, slice_as_of
from hospital_intelligence_agent.eligibility import apply_operating_status_restrictions
from hospital_intelligence_agent.feature_builder import build_inference_features
from mediflow_synthetic_pipeline import FEATURES as PHASE2_FEATURES, add_features_and_targets


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TestHospitalIntelligenceAgent(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.model_paths = [DEFAULT_MODELS_DIR / fname for fname in MODEL_FILENAMES.values()]
        cls.model_hashes_before = {str(p): _sha256(p) for p in cls.model_paths}
        cls.dataset_paths = list(DEFAULT_DATASETS_DIR.glob("*.csv"))
        cls.dataset_hashes_before = {str(p): _sha256(p) for p in cls.dataset_paths}

        cls.datasets = load_datasets(DEFAULT_DATASETS_DIR)
        cls.registry = ModelRegistry(DEFAULT_MODELS_DIR)
        cls.agent = HospitalIntelligenceAgent(
            datasets_dir=DEFAULT_DATASETS_DIR,
            models_dir=DEFAULT_MODELS_DIR,
            datasets=cls.datasets,
            model_registry=cls.registry,
        )
        cls.sample_origin = "2025-06-29T20:00:00Z"

    @classmethod
    def tearDownClass(cls) -> None:
        # Confirm Phase 1 datasets and Phase 2 models were never modified.
        for path_str, digest in cls.model_hashes_before.items():
            assert _sha256(Path(path_str)) == digest, f"Model file modified: {path_str}"
        for path_str, digest in cls.dataset_hashes_before.items():
            assert _sha256(Path(path_str)) == digest, f"Dataset file modified: {path_str}"

    # 1. User-provided UTC timestamp handling
    def test_01_user_provided_utc_timestamp_and_offset_conversion(self) -> None:
        report_utc = self.agent.generate_snapshot(as_of_timestamp_utc="2025-06-29T20:00:00Z")
        report_ist = self.agent.generate_snapshot(as_of_timestamp_utc="2025-06-30T01:30:00+05:30")
        self.assertEqual(report_utc.as_of_timestamp_utc, report_ist.as_of_timestamp_utc)
        self.assertEqual(report_utc.as_of_timestamp_utc.isoformat(), "2025-06-29T20:00:00+00:00")
        self.assertEqual(len(report_utc.hospitals), 50)

        # Default timestamp uses latest available hour in dataset.
        report_default = self.agent.generate_snapshot()
        self.assertEqual(report_default.as_of_timestamp_utc.isoformat(), "2025-06-29T23:00:00+00:00")

    def test_01b_rejects_naive_malformed_and_early_timestamps(self) -> None:
        with self.assertRaises(InvalidTimestampError):
            self.agent.generate_snapshot(as_of_timestamp_utc="2025-06-29 20:00:00")
        with self.assertRaises(InvalidTimestampError):
            self.agent.generate_snapshot(as_of_timestamp_utc="not-a-timestamp")
        with self.assertRaises(InvalidTimestampError):
            self.agent.generate_snapshot(as_of_timestamp_utc="2025-01-01T10:00:00Z")

    # 2. Exact 35-feature parity with Phase 2 training pipeline
    def test_02_exact_35_features_and_prediction_parity(self) -> None:
        self.assertEqual(len(EXPECTED_FEATURES), 35)
        self.assertEqual(EXPECTED_FEATURES, PHASE2_FEATURES)

        cs = slice_as_of(self.datasets, as_of_timestamp_utc=self.sample_origin)
        built = build_inference_features(cs)
        self.assertEqual(list(built.columns), PHASE2_FEATURES)
        self.assertEqual(built.shape, (50, 35))
        self.assertFalse(built.isna().any().any())

        # Compare feature values against Phase 2 add_features_and_targets on full data.
        p2_full = add_features_and_targets(self.datasets.beds, self.datasets.demand)
        ts = pd.Timestamp(self.sample_origin)
        p2_origin = (
            p2_full.loc[p2_full["timestamp"] == ts]
            .sort_values("hospital_id")
            .reset_index(drop=True)[PHASE2_FEATURES]
        )
        pd.testing.assert_frame_equal(built, p2_origin, check_dtype=False, rtol=1e-12, atol=1e-12)

        # Verify model predictions match Phase 2 saved prediction CSVs at the same origin.
        report = self.agent.generate_snapshot(as_of_timestamp_utc=self.sample_origin)
        pred_dir = DEFAULT_OUTPUT_ROOT / "predictions"
        for name, field in [
            ("general_beds", "predicted_occupied_general_beds_raw"),
            ("icu_beds", "predicted_occupied_icu_beds_raw"),
            ("emergency_demand", "predicted_emergency_arrivals_next_3h_raw"),
        ]:
            csv_df = pd.read_csv(pred_dir / f"{name}_predictions.csv")
            csv_ts = pd.to_datetime(csv_df["forecast_origin_timestamp_utc"], utc=True)
            saved = (
                csv_df.loc[csv_ts == ts]
                .sort_values("hospital_id")["predicted"]
                .to_numpy(dtype=float)
            )
            live = np.array([getattr(r.forecast_t_plus_3h, field) for r in report.hospitals], dtype=float)
            self.assertLessEqual(float(np.max(np.abs(live - saved))), 1e-4)

    # 3. Anti-leakage verification
    def test_03_no_future_data_leakage(self) -> None:
        origin_ts = pd.Timestamp("2025-06-20T12:00:00Z")
        clean_report = self.agent.generate_snapshot(as_of_timestamp_utc=origin_ts)

        # Corrupt ALL rows strictly AFTER origin_ts in beds, demand, and resources.
        beds_corrupt = self.datasets.beds.copy()
        demand_corrupt = self.datasets.demand.copy()
        res_corrupt = self.datasets.resources.copy()

        beds_corrupt.loc[beds_corrupt["timestamp"] > origin_ts, "occupied_general_beds"] = 99999
        beds_corrupt.loc[beds_corrupt["timestamp"] > origin_ts, "occupied_icu_beds"] = 99999
        demand_corrupt.loc[demand_corrupt["timestamp"] > origin_ts, "emergency_arrivals"] = 99999
        res_corrupt.loc[res_corrupt["timestamp"] > origin_ts, "available_general_beds"] = 0

        corrupt_agent = HospitalIntelligenceAgent(
            datasets=LoadedDatasets(
                master=self.datasets.master,
                beds=beds_corrupt,
                demand=demand_corrupt,
                resources=res_corrupt,
            ),
            model_registry=self.registry,
        )
        corrupt_report = corrupt_agent.generate_snapshot(as_of_timestamp_utc=origin_ts)

        for r_clean, r_corrupt in zip(clean_report.hospitals, corrupt_report.hospitals):
            self.assertEqual(r_clean.forecast_t_plus_3h, r_corrupt.forecast_t_plus_3h)
            self.assertEqual(r_clean.observed_dispatchable_resources, r_corrupt.observed_dispatchable_resources)

        # Direct call to build_inference_features with future rows must raise DataIntegrityError.
        bad_slice = CutoffSlice(
            as_of_timestamp_utc=origin_ts,
            master=self.datasets.master,
            beds_history=beds_corrupt,
            demand_history=demand_corrupt,
            latest_resources=self.datasets.resources.loc[self.datasets.resources["timestamp"] == origin_ts].copy(),
        )
        with self.assertRaises(DataIntegrityError):
            build_inference_features(bad_slice)

    # 4. Reject missing or stale hospital resource data
    def test_04_rejects_missing_null_and_stale_resource_data(self) -> None:
        ts = pd.Timestamp(self.sample_origin)

        # 4a. Completely missing resource rows for H005 at/before ts.
        res_missing_hosp = self.datasets.resources.loc[
            ~((self.datasets.resources["hospital_id"] == "H005") & (self.datasets.resources["timestamp"] <= ts))
        ].copy()
        with self.assertRaises(MissingResourceDataError):
            slice_as_of(
                LoadedDatasets(self.datasets.master, self.datasets.beds, self.datasets.demand, res_missing_hosp),
                as_of_timestamp_utc=ts,
            )

        # 4b. Null resource field at ts.
        res_null = self.datasets.resources.copy()
        mask = (res_null["hospital_id"] == "H003") & (res_null["timestamp"] == ts)
        res_null.loc[mask, "available_icu_beds"] = np.nan
        with self.assertRaises(MissingResourceDataError):
            slice_as_of(
                LoadedDatasets(self.datasets.master, self.datasets.beds, self.datasets.demand, res_null),
                as_of_timestamp_utc=ts,
            )

        # 4c. Stale resource row (drop exact ts row for H002 so latest is 60 min old).
        res_stale = self.datasets.resources.loc[
            ~((self.datasets.resources["hospital_id"] == "H002") & (self.datasets.resources["timestamp"] == ts))
        ].copy()
        stale_ds = LoadedDatasets(self.datasets.master, self.datasets.beds, self.datasets.demand, res_stale)
        with self.assertRaises(StaleResourceDataError):
            slice_as_of(stale_ds, as_of_timestamp_utc=ts, max_resource_staleness_minutes=0)

        # Relaxing staleness window to 60 min explicitly permits the 60-min-old record and tracks age.
        cs_allowed = slice_as_of(stale_ds, as_of_timestamp_utc=ts, max_resource_staleness_minutes=60)
        h002_age = float(
            cs_allowed.latest_resources.loc[cs_allowed.latest_resources["hospital_id"] == "H002", "resource_age_minutes"].iloc[0]
        )
        self.assertEqual(h002_age, 60.0)

        # 4d. Operating status mismatch between master and resource feed must fail.
        res_mismatch = self.datasets.resources.copy()
        m = (res_mismatch["hospital_id"] == "H002") & (res_mismatch["timestamp"] == ts)
        res_mismatch.loc[m, "operational_status"] = "Temporarily Limited"
        with self.assertRaises(DataIntegrityError):
            slice_as_of(
                LoadedDatasets(self.datasets.master, self.datasets.beds, self.datasets.demand, res_mismatch),
                as_of_timestamp_utc=ts,
            )

        # 4e. Timestamp past dataset end fails cleanly.
        with self.assertRaises(MissingResourceDataError):
            self.agent.generate_snapshot(as_of_timestamp_utc="2025-07-05T00:00:00Z")

    # 5. Completely Unavailable hospitals excluded from dispatch
    def test_05_completely_unavailable_never_dispatch_candidates(self) -> None:
        report = self.agent.generate_snapshot(as_of_timestamp_utc=self.sample_origin)
        self.assertEqual(report.summary.completely_unavailable_count, 2)
        self.assertEqual(set(report.summary.unavailable_hospital_ids), {"H017", "H043"})

        for hid in ("H017", "H043"):
            self.assertNotIn(hid, report.summary.eligible_hospital_ids)
            self.assertIn(hid, report.summary.excluded_hospital_ids)
            rec = next(r for r in report.hospitals if r.profile.hospital_id == hid)
            self.assertFalse(rec.dispatch_assessment.dispatch_eligible)
            self.assertEqual(rec.dispatch_assessment.dispatch_status, "EXCLUDED_UNAVAILABLE")
            self.assertEqual(rec.dispatch_assessment.dispatch_capacity_factor, 0.0)
            self.assertIn("OPERATING_STATUS_COMPLETELY_UNAVAILABLE", rec.dispatch_assessment.exclusion_reasons)
            for col in ALLOCATABLE_RESOURCE_COLUMNS:
                self.assertEqual(getattr(rec.observed_dispatchable_resources, col), 0)

        # Schema itself forbids marking an unavailable hospital eligible.
        with self.assertRaises(ValidationError):
            DispatchAssessment(
                dispatch_eligible=True,
                dispatch_status="ELIGIBLE",
                operating_status="Completely Unavailable",
                dispatch_capacity_factor=0.0,
                specialty_check={"required_specialties": []},
            )

        # Defensive clamping when raw feed falsely reports nonzero availability.
        ts = pd.Timestamp(self.sample_origin)
        m_row = self.datasets.master.loc[self.datasets.master["hospital_id"] == "H017"].iloc[0]
        b_row = self.datasets.beds.loc[(self.datasets.beds["hospital_id"] == "H017") & (self.datasets.beds["timestamp"] == ts)].iloc[0]
        r_row = self.datasets.resources.loc[(self.datasets.resources["hospital_id"] == "H017") & (self.datasets.resources["timestamp"] == ts)].iloc[0].copy()
        r_row["resource_age_minutes"] = 0.0
        r_row["available_general_beds"] = 25
        obs, cap, _, warnings = apply_operating_status_restrictions(m_row, b_row, r_row)
        self.assertEqual(obs.available_general_beds, 0)
        self.assertEqual(cap, 0.0)
        self.assertTrue(obs.cap_enforced_against_raw_feed)
        self.assertIn("NONZERO_RAW_RESOURCE_CLAMPED_FOR_UNAVAILABLE_HOSPITAL", warnings)

    # 6. Temporarily Limited hospitals enforce 50% dispatch restriction
    def test_06_temporarily_limited_50_percent_cap_enforced(self) -> None:
        report = self.agent.generate_snapshot(as_of_timestamp_utc=self.sample_origin)
        self.assertEqual(report.summary.temporarily_limited_count, 10)
        limited_recs = [r for r in report.hospitals if r.dispatch_assessment.operating_status == "Temporarily Limited"]
        self.assertEqual(len(limited_recs), 10)

        for rec in limited_recs:
            self.assertEqual(rec.dispatch_assessment.dispatch_capacity_factor, 0.50)
            self.assertEqual(rec.dispatch_assessment.dispatch_status, "ELIGIBLE_RESTRICTED")
            self.assertIn("TEMPORARILY_LIMITED_50_PERCENT_DISPATCH_CAP", rec.dispatch_assessment.active_restrictions)
            obs = rec.observed_dispatchable_resources
            self.assertLessEqual(obs.available_general_beds, obs.pre_restriction_occupancy_available_general_beds // 2)
            self.assertLessEqual(obs.available_icu_beds, obs.pre_restriction_occupancy_available_icu_beds // 2)
            self.assertLessEqual(obs.available_emergency_beds, rec.profile.emergency_bed_capacity // 2)
            self.assertLessEqual(obs.available_ventilators, obs.total_ventilators // 2)

        # Inflate raw feed for a Temporarily Limited hospital (H001) and verify hard clamping.
        ts = pd.Timestamp(self.sample_origin)
        m_row = self.datasets.master.loc[self.datasets.master["hospital_id"] == "H001"].iloc[0]
        b_row = self.datasets.beds.loc[(self.datasets.beds["hospital_id"] == "H001") & (self.datasets.beds["timestamp"] == ts)].iloc[0]
        r_row = self.datasets.resources.loc[(self.datasets.resources["hospital_id"] == "H001") & (self.datasets.resources["timestamp"] == ts)].iloc[0].copy()
        r_row["resource_age_minutes"] = 0.0
        r_row["available_general_beds"] = int(b_row["available_general_beds"])  # 100% > 50% cap
        obs, cap, _, warnings = apply_operating_status_restrictions(m_row, b_row, r_row)
        self.assertEqual(cap, 0.50)
        self.assertEqual(obs.available_general_beds, int(b_row["available_general_beds"]) // 2)
        self.assertTrue(obs.cap_enforced_against_raw_feed)
        self.assertTrue(any("DISPATCH_CAP_CLAMPED:available_general_beds" in w for w in warnings))

    # 7. Medical specialty & resource compatibility are hard constraints
    def test_07_medical_specialty_and_resource_hard_constraints(self) -> None:
        constraints = DispatchRequestConstraints(
            required_specialties=["cardiology", "neurology"],
            requires_icu=True,
            requires_ventilator=True,
            requires_emergency_team=True,
            min_available_general_beds=5,
        )
        report = self.agent.generate_snapshot(as_of_timestamp_utc=self.sample_origin, constraints=constraints)

        for rec in report.hospitals:
            sp = rec.profile.specialties
            obs = rec.observed_dispatchable_resources
            if rec.dispatch_assessment.dispatch_eligible:
                self.assertNotEqual(rec.dispatch_assessment.operating_status, "Completely Unavailable")
                self.assertTrue(sp.offers_cardiology)
                self.assertTrue(sp.offers_neurology)
                self.assertTrue(sp.offers_critical_care)
                self.assertGreater(obs.cardiologists_on_duty, 0)
                self.assertGreater(obs.neurologists_on_duty, 0)
                self.assertGreaterEqual(obs.available_icu_beds, 1)
                self.assertGreaterEqual(obs.available_ventilators, 1)
                self.assertGreaterEqual(obs.emergency_teams_available, 1)
                self.assertGreaterEqual(obs.available_general_beds, 5)
            else:
                self.assertTrue(len(rec.dispatch_assessment.exclusion_reasons) > 0)

        # Hospital without cardiology must fail with EXCLUDED_MEDICAL_INCOMPATIBILITY.
        non_cardio = next(
            r for r in report.hospitals
            if r.dispatch_assessment.operating_status != "Completely Unavailable"
            and not r.profile.specialties.offers_cardiology
        )
        self.assertFalse(non_cardio.dispatch_assessment.dispatch_eligible)
        self.assertEqual(non_cardio.dispatch_assessment.dispatch_status, "EXCLUDED_MEDICAL_INCOMPATIBILITY")
        self.assertIn("MISSING_REQUIRED_SPECIALTY:cardiology", non_cardio.dispatch_assessment.exclusion_reasons)

    # 8. Strict separation between predicted occupancy and observed dispatchable resources
    def test_08_predicted_occupancy_separated_from_observed_resources(self) -> None:
        report = self.agent.generate_snapshot(as_of_timestamp_utc=self.sample_origin)
        payload = report.model_dump(mode="json")

        self.assertTrue(payload["data_provenance"]["is_synthetic"])
        self.assertFalse(payload["data_provenance"]["is_live_hospital_data"])
        self.assertFalse(payload["data_provenance"]["models_retrained"])

        for h in payload["hospitals"]:
            obs = h["observed_dispatchable_resources"]
            fc = h["forecast_t_plus_3h"]
            self.assertFalse(obs["is_forecast"])
            self.assertFalse(obs["is_confirmed_live_availability"])
            self.assertTrue(obs["is_synthetic"])
            self.assertTrue(fc["is_forecast"])
            self.assertFalse(fc["is_confirmed_availability"])
            self.assertTrue(fc["is_synthetic"])
            # Forecast block must never expose "available_*_beds".
            self.assertFalse(any("available_" in k for k in fc.keys()))

    # 9. Model loading without retraining & corruption guardrails
    def test_09_models_loaded_from_existing_artifacts_without_retraining(self) -> None:
        self.assertEqual(len(self.registry.metadata), 3)
        names = {m.model_name for m in self.registry.metadata}
        self.assertEqual(names, {"general_beds", "icu_beds", "emergency_demand"})
        for m in self.registry.metadata:
            self.assertEqual(m.feature_count, 35)
            self.assertTrue(m.synthetic_only)

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ModelArtifactError):
                ModelRegistry(Path(tmp))

    # 10. JSON export round-trip & LangGraph-compatible node wrapper
    def test_10_json_export_and_langgraph_node(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "snapshot.json"
            self.agent.export_json(out_path, as_of_timestamp_utc=self.sample_origin)
            raw_json = out_path.read_text(encoding="utf-8")
            parsed = HospitalIntelligenceReport.model_validate_json(raw_json)
            self.assertEqual(parsed.summary.total_hospitals, 50)
            self.assertEqual(parsed.summary.eligible_count, 48)
            self.assertEqual(parsed.summary.excluded_count, 2)

        node_out = run_hospital_intelligence_node({
            "as_of_timestamp_utc": self.sample_origin,
            "dispatch_constraints": {"required_specialties": ["trauma_care"], "requires_emergency_team": True},
        })
        self.assertIn("hospital_intelligence", node_out)
        self.assertIn("eligible_hospital_ids", node_out)
        self.assertNotIn("H017", node_out["eligible_hospital_ids"])
        self.assertNotIn("H043", node_out["eligible_hospital_ids"])
        # Validate JSON serializability.
        json.dumps(node_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
