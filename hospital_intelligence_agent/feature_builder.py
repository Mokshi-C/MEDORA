"""Cutoff-safe feature builder matching the exact 35 Phase 2 training features.

Strictly uses only rows with ``timestamp <= as_of_timestamp_utc`` and never
computes target columns or looks ahead into future hours.
"""
from __future__ import annotations

import pandas as pd

from .config import EXPECTED_FEATURES, EXPECTED_HOSPITAL_IDS, MIN_HISTORY_HOURS
from .data_loader import CutoffSlice, DataIntegrityError


def build_inference_features(cutoff_slice: CutoffSlice) -> pd.DataFrame:
    """Construct the exact 35-column feature matrix for all 50 hospitals at ``as_of``.

    Mirrors Phase 2 ``add_features_and_targets`` feature definitions identically,
    omitting unused target shifts and dead columns (``gen_occ_current``, ``icu_occ_current``).
    """
    as_of = cutoff_slice.as_of_timestamp_utc
    beds = cutoff_slice.beds_history
    demand = cutoff_slice.demand_history

    # Defensive anti-leakage guard: reject any future row even if called directly.
    if beds["timestamp"].max() > as_of or demand["timestamp"].max() > as_of:
        raise DataIntegrityError(
            f"Future-data leakage detected: history contains timestamps after {as_of}."
        )

    # Keep only the most recent MIN_HISTORY_HOURS hours ending at as_of (still sufficient
    # for lag1, lag3, lag24, roll6_including_t, roll24_including_t and much faster).
    window_start = as_of - pd.Timedelta(hours=MIN_HISTORY_HOURS)
    beds_win = beds.loc[beds["timestamp"] >= window_start].copy()
    demand_win = demand.loc[demand["timestamp"] >= window_start].copy()

    merged = beds_win.merge(
        demand_win,
        on=["hospital_id", "timestamp", "day_of_week", "hour", "is_weekend", "is_synthetic"],
        how="inner",
        validate="one_to_one",
    )
    merged = merged.sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)

    # Re-derive calendar features strictly from UTC origin timestamp (exact Phase 2 parity).
    merged["hour"] = merged["timestamp"].dt.hour.astype(int)
    merged["day_of_week"] = merged["timestamp"].dt.day_of_week.astype(int)
    merged["is_weekend"] = (merged["day_of_week"] >= 5).astype(int)

    grouped = merged.groupby("hospital_id", sort=False)
    for col, prefix in [("occupied_general_beds", "gen"), ("occupied_icu_beds", "icu")]:
        for lag in (1, 3, 24):
            merged[f"{prefix}_occ_lag{lag}"] = grouped[col].shift(lag)
        # Current observation is complete at cutoff: rolling windows include t.
        merged[f"{prefix}_occ_roll6_including_t"] = grouped[col].transform(
            lambda s: s.rolling(6, min_periods=6).mean()
        )
        merged[f"{prefix}_occ_roll24_including_t"] = grouped[col].transform(
            lambda s: s.rolling(24, min_periods=24).mean()
        )

    # Extract strictly the forecast origin row for each of the 50 hospitals.
    at_origin = (
        merged.loc[merged["timestamp"] == as_of]
        .sort_values("hospital_id")
        .reset_index(drop=True)
    )

    if set(at_origin["hospital_id"]) != set(EXPECTED_HOSPITAL_IDS):
        missing = sorted(set(EXPECTED_HOSPITAL_IDS) - set(at_origin["hospital_id"]))
        raise DataIntegrityError(
            f"Feature matrix missing hospital(s) at {as_of}: {missing[:10]}"
        )

    features_df = at_origin[EXPECTED_FEATURES].copy()
    if list(features_df.columns) != EXPECTED_FEATURES:
        raise DataIntegrityError("Constructed feature column order does not match Phase 2 EXPECTED_FEATURES.")
    if features_df.isna().any().any():
        bad = [c for c in EXPECTED_FEATURES if features_df[c].isna().any()]
        raise DataIntegrityError(f"NaN values in constructed inference features at {as_of}: {bad}")

    return features_df
