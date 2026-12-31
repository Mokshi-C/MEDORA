"""Command-line interface for the Phase 4 Intelligent Dispatch Recommendation Agent."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .agent import IntelligentDispatchAgent

DEFAULT_DISPATCH_OUTPUT_PATH = (
    Path(__file__).resolve().parent.parent
    / "dispatch_agent_output"
    / "dispatch_recommendation.json"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the MediFlow Intelligent Dispatch Recommendation Agent on a patient "
            "request JSON file and emit a structured recommendation JSON report "
            "(human approval required; never dispatches automatically)."
        )
    )
    parser.add_argument(
        "--request",
        type=Path,
        required=True,
        help="Path to a PatientDispatchRequest JSON file.",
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
        default=DEFAULT_DISPATCH_OUTPUT_PATH,
        help="Destination JSON path for DispatchRecommendationReport (kept outside mediflow_output/ by default).",
    )
    parser.add_argument(
        "--max-alternatives",
        type=int,
        default=3,
        help="Maximum number of alternative hospitals to include (default: 3).",
    )
    parser.add_argument(
        "--max-report-age-minutes",
        type=int,
        default=0,
        help="Maximum allowed age in minutes between request and Phase 3 report (default: 0 = exact UTC match).",
    )
    parser.add_argument(
        "--max-resource-staleness-minutes",
        type=int,
        default=0,
        help="Maximum allowed per-hospital resource staleness in minutes (default: 0).",
    )
    parser.add_argument(
        "--require-constraints-match",
        action="store_true",
        help="When using --report, require request_constraints_applied in the report to match exactly.",
    )
    parser.add_argument(
        "--print-summary",
        action="store_true",
        help="Print a concise recommendation summary JSON to stdout.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    request_raw = json.loads(args.request.read_text(encoding="utf-8"))

    agent = IntelligentDispatchAgent(max_alternatives=args.max_alternatives)
    rec = agent.recommend_dispatch(
        request_input=request_raw,
        report_source=args.report,
        require_constraints_match=args.require_constraints_match,
        max_report_age_minutes=args.max_report_age_minutes,
        max_resource_staleness_minutes=args.max_resource_staleness_minutes,
    )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(rec.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    print(f"Dispatch recommendation JSON written to: {args.output.resolve()}")

    if args.print_summary:
        summary = {
            "emergency_id": rec.emergency_id,
            "patient_id": rec.patient_id,
            "dispatch_status": rec.dispatch_status,
            "recommended_hospital_id": (
                rec.recommended_hospital.hospital_id if rec.recommended_hospital else None
            ),
            "alternative_hospital_ids": [h.hospital_id for h in rec.alternative_hospitals],
            "ranked_count": len(rec.ranked_hospitals),
            "rejected_count": len(rec.rejected_hospitals),
            "escalation_required": rec.escalation_required,
            "automatic_dispatch_performed": rec.automatic_dispatch_performed,
            "requires_human_approval": rec.requires_human_approval,
        }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
