"""Command-line interface for the Phase 5 Step 5.7 End-to-End Batch Dispatch Pipeline."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .pipeline import run_batch_dispatch_pipeline, save_batch_recommendation_report
from .schemas import OptimizationObjective

DEFAULT_BATCH_OUTPUT_PATH = (
    Path(__file__).resolve().parent.parent
    / "optimization_agent_output"
    / "batch_dispatch_recommendation.json"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the end-to-end MediFlow Phase 3 -> Phase 4 -> Phase 5 batch dispatch "
            "optimization pipeline (human approval required; never dispatches automatically)."
        )
    )
    parser.add_argument(
        "--optimization-id",
        type=str,
        default="OPT-BATCH-001",
        help="Unique identifier for this batch optimization run.",
    )
    parser.add_argument(
        "--requests",
        type=Path,
        required=True,
        help="Path to a JSON file containing a list of PatientDispatchRequest objects.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional path to a pre-generated Phase 3 hospital_intelligence_report.json. Uses live Phase 3 agent when omitted.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_BATCH_OUTPUT_PATH,
        help="Destination JSON path (kept outside mediflow_output/ by default).",
    )
    parser.add_argument(
        "--objective",
        type=str,
        default=OptimizationObjective.MAXIMIZE_ASSIGNED_THEN_MINIMIZE_COST.value,
        choices=[o.value for o in OptimizationObjective],
        help="CP-SAT lexicographic optimization objective.",
    )
    parser.add_argument(
        "--max-solve-seconds",
        type=float,
        default=10.0,
        help="Maximum optimization wall-clock time budget in seconds (default: 10.0).",
    )
    parser.add_argument(
        "--max-report-age-minutes",
        type=int,
        default=0,
        help="Maximum allowed age in minutes between requests and Phase 3 report (default: 0).",
    )
    parser.add_argument(
        "--max-resource-staleness-minutes",
        type=int,
        default=0,
        help="Maximum allowed per-hospital resource staleness in minutes (default: 0).",
    )
    parser.add_argument(
        "--print-summary",
        action="store_true",
        help="Print a concise JSON summary to stdout.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    raw_requests = json.loads(args.requests.read_text(encoding="utf-8"))
    if not isinstance(raw_requests, list):
        raise ValueError("--requests JSON file must contain a top-level JSON array of requests.")

    report = run_batch_dispatch_pipeline(
        optimization_id=args.optimization_id,
        raw_requests=raw_requests,
        report_source=args.report,
        optimization_objective=OptimizationObjective(args.objective),
        max_optimization_time_seconds=args.max_solve_seconds,
        max_report_age_minutes=args.max_report_age_minutes,
        max_resource_staleness_minutes=args.max_resource_staleness_minutes,
    )
    saved_path = save_batch_recommendation_report(report, args.output)
    print(f"Batch dispatch recommendation JSON written to: {saved_path}")

    if args.print_summary:
        summary = {
            "optimization_id": report.optimization_id,
            "pipeline_status": report.pipeline_status,
            "total_submitted_requests": report.total_submitted_requests,
            "valid_request_count": report.valid_request_count,
            "rejected_request_count": report.rejected_request_count,
            "assigned_count": report.assigned_count,
            "unassigned_count": report.unassigned_count,
            "escalation_required": report.escalation_required,
            "automatic_dispatch_performed": report.automatic_dispatch_performed,
            "requires_human_approval": report.requires_human_approval,
        }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
