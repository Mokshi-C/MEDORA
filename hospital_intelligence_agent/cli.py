"""Command-line interface for running the MediFlow Hospital Intelligence Agent."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .agent import HospitalIntelligenceAgent
from .config import (
    DEFAULT_DATASETS_DIR,
    DEFAULT_INTELLIGENCE_OUTPUT_PATH,
    DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
    DEFAULT_MODELS_DIR,
    SPECIALTY_CAPABILITY_COLUMN,
)
from .schemas import DispatchRequestConstraints


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the read-only MediFlow Hospital Intelligence Agent to emit structured "
            "synthetic JSON intelligence for the Dispatch Agent."
        )
    )
    parser.add_argument(
        "--timestamp",
        type=str,
        default=None,
        help="UTC forecast origin timestamp in ISO-8601 format (e.g. '2025-06-29T20:00:00Z'). Defaults to latest dataset timestamp.",
    )
    parser.add_argument(
        "--datasets-dir",
        type=Path,
        default=DEFAULT_DATASETS_DIR,
        help="Read-only path to Phase 1 CSV datasets.",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=DEFAULT_MODELS_DIR,
        help="Read-only path to Phase 2 Joblib XGBoost pipelines.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_INTELLIGENCE_OUTPUT_PATH,
        help="Destination path for the generated JSON report (kept outside mediflow_output/ by default).",
    )
    parser.add_argument(
        "--max-staleness-minutes",
        type=int,
        default=DEFAULT_MAX_RESOURCE_STALENESS_MINUTES,
        help="Maximum allowed age in minutes for hospital resource records (default: 0 = exact UTC match).",
    )
    parser.add_argument(
        "--require-specialty",
        action="append",
        choices=sorted(SPECIALTY_CAPABILITY_COLUMN.keys()),
        default=[],
        help="Hard specialty requirement (repeatable).",
    )
    parser.add_argument("--requires-icu", action="store_true", help="Require >= 1 available ICU bed.")
    parser.add_argument("--requires-ventilator", action="store_true", help="Require critical care + >= 1 available ventilator.")
    parser.add_argument("--requires-emergency-team", action="store_true", help="Require >= 1 available emergency team.")
    parser.add_argument("--min-general-beds", type=int, default=0)
    parser.add_argument("--min-icu-beds", type=int, default=0)
    parser.add_argument("--min-emergency-beds", type=int, default=0)
    parser.add_argument("--min-ventilators", type=int, default=0)
    parser.add_argument("--min-emergency-doctors", type=int, default=0)
    parser.add_argument("--min-nurses", type=int, default=0)
    parser.add_argument("--min-emergency-teams", type=int, default=0)
    parser.add_argument("--no-specialty-staff-check", action="store_true", help="Only enforce offers_* boolean without requiring on-duty specialist > 0.")
    parser.add_argument("--print-summary", action="store_true", help="Print the report summary JSON to stdout.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    has_constraints = any([
        args.require_specialty,
        args.requires_icu,
        args.requires_ventilator,
        args.requires_emergency_team,
        args.min_general_beds > 0,
        args.min_icu_beds > 0,
        args.min_emergency_beds > 0,
        args.min_ventilators > 0,
        args.min_emergency_doctors > 0,
        args.min_nurses > 0,
        args.min_emergency_teams > 0,
        args.no_specialty_staff_check,
    ])
    constraints = (
        DispatchRequestConstraints(
            required_specialties=args.require_specialty,
            require_staff_on_duty_for_specialties=not args.no_specialty_staff_check,
            requires_icu=args.requires_icu,
            requires_ventilator=args.requires_ventilator,
            requires_emergency_team=args.requires_emergency_team,
            min_available_general_beds=args.min_general_beds,
            min_available_icu_beds=args.min_icu_beds,
            min_available_emergency_beds=args.min_emergency_beds,
            min_available_ventilators=args.min_ventilators,
            min_emergency_doctors=args.min_emergency_doctors,
            min_nurses=args.min_nurses,
            min_emergency_teams=args.min_emergency_teams,
        )
        if has_constraints
        else None
    )

    agent = HospitalIntelligenceAgent(
        datasets_dir=args.datasets_dir,
        models_dir=args.models_dir,
    )
    report = agent.export_json(
        output_path=args.output,
        as_of_timestamp_utc=args.timestamp,
        constraints=constraints,
        max_resource_staleness_minutes=args.max_staleness_minutes,
    )
    print(f"Hospital intelligence JSON written to: {args.output.resolve()}")
    if args.print_summary:
        print(json.dumps(report.summary.model_dump(mode="json"), indent=2))


if __name__ == "__main__":
    main()
