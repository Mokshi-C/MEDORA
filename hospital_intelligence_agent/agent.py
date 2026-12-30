"""Core Hospital Intelligence Agent orchestrator and LangGraph-ready node wrapper."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import (
    DEFAULT_DATASETS_DIR,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DEFAULT_MODEL_CAVEATS,
    DEFAULT_MODELS_DIR,
    EXPECTED_FEATURES,
    FORECAST_HORIZON_HOURS,
    SAFETY_DISCLAIMER,
    SCHEMA_VERSION,
)
from .data_loader import LoadedDatasets, load_datasets, slice_as_of
from .eligibility import apply_operating_status_restrictions, evaluate_hospital_eligibility
from .feature_builder import build_inference_features
from .model_registry import ModelRegistry
from .schemas import (
    DataProvenance,
    DispatchRequestConstraints,
    ForecastTPlus3H,
    HospitalIntelligenceRecord,
    HospitalIntelligenceReport,
    HospitalProfile,
    IntelligenceSummary,
    SpecialtyCapabilities,
    SurgeRiskLevel,
)


def _compute_advisory_surge_risk(
    operating_status: str,
    gen_util: float,
    icu_util: float,
) -> SurgeRiskLevel:
    if operating_status == "Completely Unavailable":
        return "NOT_APPLICABLE_UNAVAILABLE"
    peak = max(gen_util, icu_util)
    if peak >= 0.90:
        return "CRITICAL"
    if peak >= 0.80:
        return "HIGH"
    if peak >= 0.65:
        return "MODERATE"
    return "LOW"


class HospitalIntelligenceAgent:
    """Produces validated, synthetic-only hospital intelligence JSON for the Dispatch Agent.

    Strictly read-only with respect to Phase 1 datasets and Phase 2 Joblib models.
    Never retrains models, never diagnoses patients, and never conflates predicted
    occupancy with observed dispatchable resources.
    """

    def __init__(
        self,
        datasets_dir: Path = DEFAULT_DATASETS_DIR,
        models_dir: Path = DEFAULT_MODELS_DIR,
        datasets: Optional[LoadedDatasets] = None,
        model_registry: Optional[ModelRegistry] = None,
    ) -> None:
        self.datasets_dir = Path(datasets_dir)
        self.models_dir = Path(models_dir)
        self.datasets = datasets if datasets is not None else load_datasets(self.datasets_dir)
        self.model_registry = (
            model_registry if model_registry is not None else ModelRegistry(self.models_dir)
        )

    def generate_snapshot(
        self,
        as_of_timestamp_utc: str | datetime | pd.Timestamp | None = None,
        constraints: Optional[DispatchRequestConstraints] = None,
        max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    ) -> HospitalIntelligenceReport:
        """Generate a complete 50-hospital intelligence report at ``as_of_timestamp_utc``."""
        cutoff_slice = slice_as_of(
            self.datasets,
            as_of_timestamp_utc=as_of_timestamp_utc,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
        as_of = cutoff_slice.as_of_timestamp_utc

        # Build exact 35 features using ONLY rows with timestamp <= as_of.
        features_df = build_inference_features(cutoff_slice)
        predictions = self.model_registry.predict_all(features_df)

        # Align current occupancy rows strictly at as_of sorted by hospital_id.
        current_beds = (
            cutoff_slice.beds_history.loc[cutoff_slice.beds_history["timestamp"] == as_of]
            .sort_values("hospital_id")
            .reset_index(drop=True)
        )
        master_df = cutoff_slice.master
        res_df = cutoff_slice.latest_resources

        # Verify strict positional alignment across all four frames and prediction vector.
        expected_ids = master_df["hospital_id"].astype(str).tolist()
        if (
            current_beds["hospital_id"].astype(str).tolist() != expected_ids
            or res_df["hospital_id"].astype(str).tolist() != expected_ids
            or predictions.hospital_ids != expected_ids
        ):
            raise RuntimeError("Internal hospital_id alignment mismatch across data and model predictions.")

        occ_target_ts = (as_of + pd.Timedelta(hours=FORECAST_HORIZON_HOURS)).to_pydatetime()
        demand_start_ts = (as_of + pd.Timedelta(hours=1)).to_pydatetime()
        demand_end_ts = occ_target_ts
        origin_dt = as_of.to_pydatetime()

        records: List[HospitalIntelligenceRecord] = []
        eligible_ids: List[str] = []
        restricted_eligible_ids: List[str] = []
        excluded_ids: List[str] = []
        unavailable_ids: List[str] = []
        operational_count = 0
        limited_count = 0
        unavailable_count = 0

        for idx in range(len(master_df)):
            m_row = master_df.iloc[idx]
            b_row = current_beds.iloc[idx]
            r_row = res_df.iloc[idx]
            hid = str(m_row["hospital_id"])
            op_status = str(m_row["operating_status"])

            if op_status == "Operational":
                operational_count += 1
            elif op_status == "Temporarily Limited":
                limited_count += 1
            else:
                unavailable_count += 1
                unavailable_ids.append(hid)

            # 1. Profile
            profile = HospitalProfile(
                hospital_id=hid,
                hospital_name=str(m_row["hospital_name"]),
                hospital_type=str(m_row["hospital_type"]),  # type: ignore[arg-type]
                city=str(m_row["city"]),
                state=str(m_row["state"]),
                latitude=float(m_row["latitude"]),
                longitude=float(m_row["longitude"]),
                address=str(m_row["address"]),
                hospital_contact=str(m_row["hospital_contact"]),
                total_bed_capacity=int(m_row["total_bed_capacity"]),
                general_bed_capacity=int(m_row["general_bed_capacity"]),
                icu_bed_capacity=int(m_row["icu_bed_capacity"]),
                emergency_bed_capacity=int(m_row["emergency_bed_capacity"]),
                ventilator_capacity=int(m_row["ventilator_capacity"]),
                operational_general_beds=int(b_row["operational_general_beds"]),
                operational_icu_beds=int(b_row["operational_icu_beds"]),
                reserved_beds_total=int(b_row["reserved_beds"]),
                blocked_beds_total=int(b_row["blocked_beds"]),
                specialties=SpecialtyCapabilities(
                    offers_cardiology=bool(m_row["offers_cardiology"]),
                    offers_neurology=bool(m_row["offers_neurology"]),
                    offers_trauma_care=bool(m_row["offers_trauma_care"]),
                    offers_orthopaedics=bool(m_row["offers_orthopaedics"]),
                    offers_emergency_care=bool(m_row["offers_emergency_care"]),
                    offers_critical_care=bool(m_row["offers_critical_care"]),
                ),
            )

            # 2. Observed dispatchable resources (strictly separated from forecasts)
            observed, cap_factor, active_restrictions, warnings = apply_operating_status_restrictions(
                master_row=m_row, bed_row=b_row, res_row=r_row
            )

            # 3. Hard-constraint eligibility evaluation (NO forecast inputs!)
            assessment = evaluate_hospital_eligibility(
                master_row=m_row,
                observed=observed,
                cap_factor=cap_factor,
                active_restrictions=active_restrictions,
                warnings=warnings,
                constraints=constraints,
            )

            if assessment.dispatch_eligible:
                eligible_ids.append(hid)
                if assessment.dispatch_status == "ELIGIBLE_RESTRICTED":
                    restricted_eligible_ids.append(hid)
            else:
                excluded_ids.append(hid)

            # 4. Separate ML forecasts (advisory only)
            pred_gen_raw = float(predictions.general_beds_raw[idx])
            pred_icu_raw = float(predictions.icu_beds_raw[idx])
            pred_dem_raw = float(predictions.emergency_demand_raw[idx])
            op_gen_cap = max(int(b_row["operational_general_beds"]), 1)
            op_icu_cap = max(int(b_row["operational_icu_beds"]), 1)
            gen_util = round(pred_gen_raw / op_gen_cap, 4)
            icu_util = round(pred_icu_raw / op_icu_cap, 4)

            forecast = ForecastTPlus3H(
                forecast_origin_timestamp_utc=origin_dt,
                occupancy_target_timestamp_utc=occ_target_ts,
                demand_target_start_timestamp_utc=demand_start_ts,
                demand_target_end_timestamp_utc=demand_end_ts,
                predicted_occupied_general_beds_raw=round(pred_gen_raw, 4),
                predicted_occupied_general_beds_rounded=int(round(pred_gen_raw)),
                predicted_occupied_icu_beds_raw=round(pred_icu_raw, 4),
                predicted_occupied_icu_beds_rounded=int(round(pred_icu_raw)),
                predicted_emergency_arrivals_next_3h_raw=round(pred_dem_raw, 4),
                predicted_emergency_arrivals_next_3h_rounded=int(round(pred_dem_raw)),
                projected_general_utilization_ratio=gen_util,
                projected_icu_utilization_ratio=icu_util,
                general_forecast_exceeds_operational_cap=(pred_gen_raw > int(b_row["operational_general_beds"])),
                icu_forecast_exceeds_operational_cap=(pred_icu_raw > int(b_row["operational_icu_beds"])),
                advisory_surge_risk_indicator=_compute_advisory_surge_risk(op_status, gen_util, icu_util),
            )

            records.append(
                HospitalIntelligenceRecord(
                    profile=profile,
                    dispatch_assessment=assessment,
                    observed_dispatchable_resources=observed,
                    forecast_t_plus_3h=forecast,
                )
            )

        summary = IntelligenceSummary(
            total_hospitals=len(records),
            operational_count=operational_count,
            temporarily_limited_count=limited_count,
            completely_unavailable_count=unavailable_count,
            eligible_count=len(eligible_ids),
            eligible_restricted_count=len(restricted_eligible_ids),
            excluded_count=len(excluded_ids),
            eligible_hospital_ids=eligible_ids,
            restricted_eligible_hospital_ids=restricted_eligible_ids,
            excluded_hospital_ids=excluded_ids,
            unavailable_hospital_ids=unavailable_ids,
        )

        return HospitalIntelligenceReport(
            schema_version=SCHEMA_VERSION,
            generated_at_utc=datetime.now(timezone.utc),
            as_of_timestamp_utc=origin_dt,
            forecast_horizon_hours=FORECAST_HORIZON_HOURS,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
            data_provenance=DataProvenance(disclaimer=SAFETY_DISCLAIMER),
            request_constraints_applied=constraints,
            feature_columns_used=list(EXPECTED_FEATURES),
            models_loaded=self.model_registry.metadata,
            model_caveats=list(DEFAULT_MODEL_CAVEATS),
            safety_notices=[
                SAFETY_DISCLAIMER,
                "Completely Unavailable hospitals are always excluded from eligible_hospital_ids.",
                "Temporarily Limited hospitals enforce a hard 50% dispatch capacity cap.",
                "Medical specialty and resource compatibility checks are hard constraints and are never overridden by ML forecasts.",
                "No clinical diagnosis or patient severity determination is performed by this agent.",
            ],
            summary=summary,
            hospitals=records,
        )

    def export_json(
        self,
        output_path: Path,
        as_of_timestamp_utc: str | datetime | pd.Timestamp | None = None,
        constraints: Optional[DispatchRequestConstraints] = None,
        max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
        indent: int = 2,
    ) -> HospitalIntelligenceReport:
        """Generate a report and write validated JSON to ``output_path``."""
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        report = self.generate_snapshot(
            as_of_timestamp_utc=as_of_timestamp_utc,
            constraints=constraints,
            max_resource_staleness_minutes=max_resource_staleness_minutes,
        )
        output_path.write_text(
            json.dumps(report.model_dump(mode="json"), indent=indent),
            encoding="utf-8",
        )
        return report


def run_hospital_intelligence_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """LangGraph-compatible node function for future multi-agent orchestration.

    Expected optional state keys:
        - ``as_of_timestamp_utc``: ISO-8601 UTC string (or datetime)
        - ``dispatch_constraints``: dict matching ``DispatchRequestConstraints``
        - ``max_resource_staleness_minutes``: int (defaults to 0)
        - ``datasets_dir`` / ``models_dir``: optional custom read-only paths

    Returns a partial state update dict containing ``hospital_intelligence``.
    """
    raw_constraints = state.get("dispatch_constraints")
    constraints = (
        DispatchRequestConstraints.model_validate(raw_constraints)
        if raw_constraints is not None
        else None
    )
    agent = HospitalIntelligenceAgent(
        datasets_dir=Path(state.get("datasets_dir", DEFAULT_DATASETS_DIR)),
        models_dir=Path(state.get("models_dir", DEFAULT_MODELS_DIR)),
    )
    report = agent.generate_snapshot(
        as_of_timestamp_utc=state.get("as_of_timestamp_utc"),
        constraints=constraints,
        max_resource_staleness_minutes=int(
            state.get("max_resource_staleness_minutes", DEFAULT_MAX_RESOURCE_STALENESS_MINUTES)
        ),
    )
    return {
        "hospital_intelligence": report.model_dump(mode="json"),
        "eligible_hospital_ids": list(report.summary.eligible_hospital_ids),
    }
