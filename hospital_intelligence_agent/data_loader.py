"""Read-only dataset loader, UTC timestamp slicing, and staleness validation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Tuple

import numpy as np
import pandas as pd

from .config import (
    BED_COLUMNS,
    DATASET_FILENAMES,
    DEFAULT_DATASETS_DIR,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DEMAND_COLUMNS,
    EXPECTED_HOSPITAL_COUNT,
    EXPECTED_HOSPITAL_IDS,
    MASTER_COLUMNS,
    MIN_HISTORY_HOURS,
    OPERATING_STATUSES,
    RESOURCE_COLUMNS,
    RESOURCE_NUMERIC_COLUMNS,
    RESOURCE_STATUSES,
)


class DataIntegrityError(ValueError):
    """Raised when synthetic source datasets fail schema or consistency checks."""


class MissingResourceDataError(DataIntegrityError):
    """Raised when required hospital resource records or fields are missing."""


class StaleResourceDataError(DataIntegrityError):
    """Raised when hospital resource data is older than the allowed staleness window."""


class InvalidTimestampError(ValueError):
    """Raised when the caller supplies an invalid, ambiguous, or unsupported UTC timestamp."""


@dataclass(frozen=True)
class LoadedDatasets:
    master: pd.DataFrame
    beds: pd.DataFrame
    demand: pd.DataFrame
    resources: pd.DataFrame

    @property
    def min_timestamp_utc(self) -> pd.Timestamp:
        return self.beds["timestamp"].min()

    @property
    def max_timestamp_utc(self) -> pd.Timestamp:
        return self.beds["timestamp"].max()


@dataclass(frozen=True)
class CutoffSlice:
    """Strictly historical slice containing ONLY observations with ``timestamp <= as_of_utc``."""

    as_of_timestamp_utc: pd.Timestamp
    master: pd.DataFrame
    beds_history: pd.DataFrame
    demand_history: pd.DataFrame
    latest_resources: pd.DataFrame


def parse_utc_timestamp(value: str | datetime | pd.Timestamp | None,
                        default_ts: pd.Timestamp) -> pd.Timestamp:
    """Parse a user-provided timestamp into a strict UTC ``pd.Timestamp``.

    Rejects timezone-naive strings/datetimes to avoid silent local-time errors.
    Converts explicit timezone offsets (e.g. ``+05:30``) to UTC.
    """
    if value is None:
        return default_ts.tz_convert("UTC") if default_ts.tzinfo else default_ts.tz_localize("UTC")
    try:
        ts = pd.Timestamp(value)
    except Exception as exc:
        raise InvalidTimestampError(f"Could not parse timestamp {value!r}: {exc}") from exc
    if pd.isna(ts):
        raise InvalidTimestampError("Provided timestamp is NaT/null.")
    if ts.tzinfo is None:
        raise InvalidTimestampError(
            f"Timestamp {value!r} is timezone-naive. Provide an explicit UTC timestamp "
            "(e.g. '2025-06-29T20:00:00Z' or '+00:00')."
        )
    return ts.tz_convert("UTC")


def _check_schema(df: pd.DataFrame, expected: list[str], name: str) -> None:
    if list(df.columns) != expected:
        raise DataIntegrityError(
            f"{name} schema mismatch. Expected {expected}, got {list(df.columns)}"
        )


def _check_hospital_ids(df: pd.DataFrame, name: str) -> None:
    expected = set(EXPECTED_HOSPITAL_IDS)
    actual = set(df["hospital_id"].astype(str))
    if actual != expected or len(actual) != EXPECTED_HOSPITAL_COUNT:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise DataIntegrityError(
            f"{name} hospital_id set mismatch. Missing={missing[:5]}, Extra={extra[:5]}"
        )


def load_datasets(datasets_dir: Path = DEFAULT_DATASETS_DIR) -> LoadedDatasets:
    """Load all four Phase 1 synthetic CSV datasets in read-only mode."""
    paths: Dict[str, Path] = {k: datasets_dir / v for k, v in DATASET_FILENAMES.items()}
    for key, path in paths.items():
        if not path.is_file():
            raise FileNotFoundError(f"Required dataset '{key}' not found: {path}")

    master = pd.read_csv(paths["master"])
    beds = pd.read_csv(paths["beds"])
    demand = pd.read_csv(paths["demand"])
    resources = pd.read_csv(paths["resources"])

    _check_schema(master, MASTER_COLUMNS, "synthetic_hospital_master.csv")
    _check_schema(beds, BED_COLUMNS, "synthetic_bed_occupancy.csv")
    _check_schema(demand, DEMAND_COLUMNS, "synthetic_emergency_demand.csv")
    _check_schema(resources, RESOURCE_COLUMNS, "synthetic_hospital_resource_availability.csv")

    for name, frame in [
        ("master", master), ("beds", beds), ("demand", demand), ("resources", resources)
    ]:
        _check_hospital_ids(frame, name)
        if not frame["is_synthetic"].eq(True).all():
            raise DataIntegrityError(f"{name} contains rows not labeled is_synthetic=True")

    if master["hospital_id"].duplicated().any():
        raise DataIntegrityError("Duplicate hospital_id in synthetic_hospital_master.csv")
    if not master["operating_status"].isin(OPERATING_STATUSES).all():
        raise DataIntegrityError("Invalid operating_status in synthetic_hospital_master.csv")

    beds["timestamp"] = pd.to_datetime(beds["timestamp"], utc=True)
    demand["timestamp"] = pd.to_datetime(demand["timestamp"], utc=True)
    resources["timestamp"] = pd.to_datetime(resources["timestamp"], utc=True)

    beds = beds.sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)
    demand = demand.sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)
    resources = resources.sort_values(["hospital_id", "timestamp"]).reset_index(drop=True)

    if beds.duplicated(["hospital_id", "timestamp"]).any():
        raise DataIntegrityError("Duplicate (hospital_id, timestamp) in beds dataset")
    if demand.duplicated(["hospital_id", "timestamp"]).any():
        raise DataIntegrityError("Duplicate (hospital_id, timestamp) in demand dataset")
    if resources.duplicated(["hospital_id", "timestamp"]).any():
        raise DataIntegrityError("Duplicate (hospital_id, timestamp) in resources dataset")

    return LoadedDatasets(master=master, beds=beds, demand=demand, resources=resources)


def slice_as_of(
    datasets: LoadedDatasets,
    as_of_timestamp_utc: str | datetime | pd.Timestamp | None = None,
    max_resource_staleness_minutes: int = DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
) -> CutoffSlice:
    """Slice datasets strictly at ``<= as_of_timestamp_utc`` and validate freshness.

    Raises:
        InvalidTimestampError: If timestamp is malformed, timezone-naive, or lacks
            the 24-hour history required for lag/rolling features.
        MissingResourceDataError: If any hospital lacks a valid resource row or
            has null/invalid required resource fields.
        StaleResourceDataError: If any hospital's latest resource row at or before
            ``as_of_timestamp_utc`` is older than ``max_resource_staleness_minutes``.
    """
    if max_resource_staleness_minutes < 0:
        raise ValueError("max_resource_staleness_minutes must be >= 0")

    as_of = parse_utc_timestamp(as_of_timestamp_utc, datasets.max_timestamp_utc)
    min_required = datasets.min_timestamp_utc + pd.Timedelta(hours=MIN_HISTORY_HOURS - 1)
    if as_of < min_required:
        raise InvalidTimestampError(
            f"Timestamp {as_of} does not have {MIN_HISTORY_HOURS}h of prior history "
            f"(earliest supported origin: {min_required})."
        )

    # Strict anti-leakage cutoff: discard ALL rows strictly after as_of.
    beds_hist = datasets.beds.loc[datasets.beds["timestamp"] <= as_of].copy()
    demand_hist = datasets.demand.loc[datasets.demand["timestamp"] <= as_of].copy()
    res_hist = datasets.resources.loc[datasets.resources["timestamp"] <= as_of].copy()

    # Verify exact current observation exists for every hospital in beds and demand.
    for label, hist in [("beds", beds_hist), ("demand", demand_hist)]:
        if hist.empty:
            raise MissingResourceDataError(f"No {label} records available at or before {as_of}.")
        at_origin = hist.loc[hist["timestamp"] == as_of]
        if set(at_origin["hospital_id"]) != set(EXPECTED_HOSPITAL_IDS):
            missing = sorted(set(EXPECTED_HOSPITAL_IDS) - set(at_origin["hospital_id"]))
            raise MissingResourceDataError(
                f"Missing {label} observations at origin {as_of} for {len(missing)} hospital(s): "
                f"{missing[:5]}"
            )
        if hist.groupby("hospital_id").size().min() < MIN_HISTORY_HOURS:
            raise InvalidTimestampError(
                f"Insufficient {label} history (<{MIN_HISTORY_HOURS} rows) for at least one hospital at {as_of}."
            )

    # Validate resources presence, completeness, and staleness for ALL 50 hospitals.
    if res_hist.empty:
        raise MissingResourceDataError(f"No hospital resource records available at or before {as_of}.")

    latest_resources = (
        res_hist.sort_values(["hospital_id", "timestamp"])
        .groupby("hospital_id", as_index=False, sort=True)
        .tail(1)
        .reset_index(drop=True)
    )
    present_ids = set(latest_resources["hospital_id"].astype(str))
    missing_ids = sorted(set(EXPECTED_HOSPITAL_IDS) - present_ids)
    if missing_ids:
        raise MissingResourceDataError(
            f"Missing resource records at or before {as_of} for {len(missing_ids)} hospital(s): "
            f"{missing_ids[:10]}"
        )

    # Check staleness strictly per hospital.
    ages_minutes = (as_of - latest_resources["timestamp"]).dt.total_seconds() / 60.0
    if (ages_minutes < 0).any():
        raise DataIntegrityError("Future resource timestamp leaked past as_of_timestamp_utc.")
    stale_mask = ages_minutes > float(max_resource_staleness_minutes)
    if stale_mask.any():
        stale_rows = latest_resources.loc[stale_mask, ["hospital_id", "timestamp"]].copy()
        stale_rows["age_minutes"] = ages_minutes.loc[stale_mask].round(2)
        sample = stale_rows.head(5).to_dict(orient="records")
        raise StaleResourceDataError(
            f"Stale hospital resource data detected at {as_of} for {int(stale_mask.sum())} hospital(s) "
            f"(max allowed staleness: {max_resource_staleness_minutes} min). Sample: {sample}"
        )

    # Reject nulls, negative numbers, or invalid statuses in latest resource snapshot.
    required_cols = RESOURCE_NUMERIC_COLUMNS + ["operational_status", "resource_status", "data_source"]
    if latest_resources[required_cols].isna().any().any():
        bad_cols = [c for c in required_cols if latest_resources[c].isna().any()]
        raise MissingResourceDataError(
            f"Null/missing values found in hospital resource columns at {as_of}: {bad_cols}"
        )
    numeric_vals = latest_resources[RESOURCE_NUMERIC_COLUMNS].to_numpy(dtype=float)
    if not np.isfinite(numeric_vals).all():
        raise MissingResourceDataError(f"Non-finite values in hospital resources at {as_of}.")
    if (numeric_vals < 0).any():
        raise DataIntegrityError(f"Negative resource count detected at {as_of}.")
    if not latest_resources["operational_status"].isin(OPERATING_STATUSES).all():
        raise DataIntegrityError(f"Invalid operational_status in resources at {as_of}.")
    if not latest_resources["resource_status"].isin(RESOURCE_STATUSES).all():
        raise DataIntegrityError(f"Invalid resource_status in resources at {as_of}.")

    # Reconcile master.operating_status vs resources.operational_status (column name differs!).
    merged_status = latest_resources[["hospital_id", "operational_status"]].merge(
        datasets.master[["hospital_id", "operating_status"]],
        on="hospital_id",
        how="inner",
        validate="one_to_one",
    )
    mismatches = merged_status.loc[
        merged_status["operational_status"] != merged_status["operating_status"]
    ]
    if not mismatches.empty:
        raise DataIntegrityError(
            f"operating_status mismatch between master and resource feed: "
            f"{mismatches.head(5).to_dict(orient='records')}"
        )

    # Check hospital_id alignment and order check.
    latest_resources = latest_resources.copy()
    latest_resources["resource_age_minutes"] = ages_minutes.to_numpy(dtype=float)

    # Confirm no future records snuck into history slices.
    assert beds_hist["timestamp"].max() <= as_of
    assert demand_hist["timestamp"].max() <= as_of
    assert latest_resources["timestamp"].max() <= as_of

    return CutoffSlice(
        as_of_timestamp_utc=as_of,
        master=datasets.master.sort_values("hospital_id").reset_index(drop=True),
        beds_history=beds_hist,
        demand_history=demand_hist,
        latest_resources=latest_resources.sort_values("hospital_id").reset_index(drop=True),
    )
