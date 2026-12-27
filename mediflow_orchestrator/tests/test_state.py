"""Unit tests for Phase 6 Step 6.2: LangGraph state, approval, freshness & audit schemas."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mediflow_orchestrator.state import (
    HumanApprovalDecision,
    HumanApprovalDecisionType,
    HumanApprovalPayload,
    InvalidHumanApprovalError,
    NodeAuditEntry,
    OrchestratedDispatchReport,
    Phase4AdvisoryRankingSummary,
    StaleApprovalDataError,
    UnauthorizedReviewerError,
    WorkflowStateError,
    build_initial_workflow_state,
    check_approval_resume_freshness,
    validate_human_decision_against_assignments,
)

T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)
T_PAUSE = T0 + timedelta(minutes=1)
T_RESUME_FRESH = T0 + timedelta(minutes=5)
T_RESUME_STALE_PAUSE = T0 + timedelta(minutes=20)


class TestMediFlowOrchestratorState(unittest.TestCase):
    """Pure-Python validation tests for Step 6.2 state & human-approval schemas."""

    def test_01_initial_workflow_state_is_json_serializable_and_safe(self) -> None:
        state = build_initial_workflow_state(
            workflow_id="WF-001",
            optimization_id="OPT-001",
            raw_requests=[{"emergency_id": "EMG-1", "patient_id": "P1"}],
            as_of_timestamp_utc=T0,
            max_approval_pause_minutes=15,
            include_phase4_ranking_context=True,
        )
        encoded = json.dumps(state)
        decoded = json.loads(encoded)
        self.assertEqual(decoded["workflow_id"], "WF-001")
        self.assertEqual(decoded["pipeline_status"], "INITIALIZED")
        self.assertTrue(decoded["include_phase4_ranking_context"])
        self.assertTrue(decoded["human_approval_required"])
        self.assertFalse(decoded["automatic_dispatch_performed"])
        self.assertTrue(decoded["requires_human_approval"])
        self.assertFalse(decoded["bed_reserved"])
        self.assertFalse(decoded["ambulance_dispatched"])
        self.assertFalse(decoded["forecast_used_as_capacity"])
        self.assertTrue(decoded["is_synthetic_data"])
        self.assertFalse(decoded["is_live_hospital_data"])
        self.assertFalse(decoded["llm_used_for_clinical_decisions"])

        with self.assertRaises(WorkflowStateError):
            build_initial_workflow_state("", "OPT-1", [])
        with self.assertRaises(WorkflowStateError):
            build_initial_workflow_state("WF-1", "OPT-1", [], max_approval_pause_minutes=-1)

    def test_02_human_approval_decision_blocks_ai_llm_and_bad_inputs(self) -> None:
        valid = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.APPROVED,
            approved_emergency_ids=["EMG-1", "EMG-2", "EMG-1"],
            reviewer_note="Confirmed capacity directly with receiving hospitals.",
            decided_at_utc=datetime(2025, 6, 30, 1, 35, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        )
        self.assertEqual(valid.approved_emergency_ids, ["EMG-1", "EMG-2"])
        self.assertEqual(valid.decided_at_utc.utcoffset(), timedelta(0))
        self.assertEqual(valid.actor_type, "HUMAN")
        self.assertFalse(valid.llm_approved)
        self.assertFalse(valid.auto_dispatched)

        for bad_actor in ("LLM", "ai", "gpt-4", "mediflow-bot", "auto_approver", "   "):
            with self.assertRaises((UnauthorizedReviewerError, ValidationError)):
                HumanApprovalDecision(
                    reviewer_id=bad_actor,
                    decision=HumanApprovalDecisionType.APPROVED,
                    approved_emergency_ids=["EMG-1"],
                    reviewer_note="Attempted automated approval.",
                    decided_at_utc=T_RESUME_FRESH,
                )

        # Blank note rejected
        with self.assertRaises(ValidationError):
            HumanApprovalDecision(
                reviewer_id="DR-SUP-01",
                decision=HumanApprovalDecisionType.APPROVED,
                approved_emergency_ids=["EMG-1"],
                reviewer_note="   ",
                decided_at_utc=T_RESUME_FRESH,
            )

        # Naive timestamp rejected
        with self.assertRaises(ValidationError):
            HumanApprovalDecision(
                reviewer_id="DR-SUP-01",
                decision=HumanApprovalDecisionType.APPROVED,
                approved_emergency_ids=["EMG-1"],
                reviewer_note="Valid note.",
                decided_at_utc=datetime(2025, 6, 29, 20, 5, 0),
            )

        # REJECTED cannot carry approved_emergency_ids
        with self.assertRaises(ValidationError):
            HumanApprovalDecision(
                reviewer_id="DR-SUP-01",
                decision=HumanApprovalDecisionType.REJECTED,
                approved_emergency_ids=["EMG-1"],
                reviewer_note="Rejected due to diversion.",
                decided_at_utc=T_RESUME_FRESH,
            )

        # APPROVED cannot have empty approved_emergency_ids
        with self.assertRaises(ValidationError):
            HumanApprovalDecision(
                reviewer_id="DR-SUP-01",
                decision=HumanApprovalDecisionType.APPROVED,
                approved_emergency_ids=[],
                reviewer_note="Empty approval attempt.",
                decided_at_utc=T_RESUME_FRESH,
            )

    def test_03_resume_freshness_validation_triggers_reassessment(self) -> None:
        fresh = check_approval_resume_freshness(
            as_of_timestamp_utc=T0,
            paused_at_utc=T_PAUSE,
            resumed_at_utc=T_RESUME_FRESH,
            max_approval_pause_minutes=15,
        )
        self.assertTrue(fresh.is_fresh)
        self.assertFalse(fresh.requires_reassessment)
        self.assertEqual(fresh.reason_code, "FRESH")

        stale_pause = check_approval_resume_freshness(
            as_of_timestamp_utc=T0,
            paused_at_utc=T_PAUSE,
            resumed_at_utc=T_RESUME_STALE_PAUSE,
            max_approval_pause_minutes=15,
        )
        self.assertFalse(stale_pause.is_fresh)
        self.assertTrue(stale_pause.requires_reassessment)
        self.assertEqual(stale_pause.reason_code, "PAUSE_WINDOW_EXCEEDED")

        stale_data_age = check_approval_resume_freshness(
            as_of_timestamp_utc=T0,
            paused_at_utc=T0 + timedelta(minutes=10),
            resumed_at_utc=T0 + timedelta(minutes=12),
            max_approval_pause_minutes=15,
            max_data_age_minutes=10,
        )
        self.assertFalse(stale_data_age.is_fresh)
        self.assertTrue(stale_data_age.requires_reassessment)
        self.assertEqual(stale_data_age.reason_code, "DATA_AGE_EXCEEDED")

        regressed = check_approval_resume_freshness(
            as_of_timestamp_utc=T0,
            paused_at_utc=T_PAUSE,
            resumed_at_utc=T0,
            max_approval_pause_minutes=15,
        )
        self.assertFalse(regressed.is_fresh)
        self.assertTrue(regressed.requires_reassessment)
        self.assertEqual(regressed.reason_code, "CLOCK_REGRESSION_DETECTED")

        missing_ts = check_approval_resume_freshness(
            as_of_timestamp_utc=None,
            paused_at_utc=T_PAUSE,
            resumed_at_utc=T_RESUME_FRESH,
            max_approval_pause_minutes=15,
        )
        self.assertFalse(missing_ts.is_fresh)
        self.assertTrue(missing_ts.requires_reassessment)
        self.assertEqual(missing_ts.reason_code, "MISSING_TIMESTAMP")

    def test_04_decision_validation_against_assignments_and_staleness(self) -> None:
        fresh = check_approval_resume_freshness(T0, T_PAUSE, T_RESUME_FRESH, max_approval_pause_minutes=15)
        stale = check_approval_resume_freshness(T0, T_PAUSE, T_RESUME_STALE_PAUSE, max_approval_pause_minutes=15)

        approve_all = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.APPROVED,
            approved_emergency_ids=["EMG-1", "EMG-2"],
            reviewer_note="All assignments verified.",
            decided_at_utc=T_RESUME_FRESH,
        )
        # Valid full approval with fresh data
        validate_human_decision_against_assignments(approve_all, ["EMG-1", "EMG-2"], fresh, T_PAUSE)

        # Stale data MUST block approval
        with self.assertRaises(StaleApprovalDataError):
            validate_human_decision_against_assignments(approve_all, ["EMG-1", "EMG-2"], stale, T_PAUSE)

        # REJECTED still allowed even when data is stale
        reject = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.REJECTED,
            approved_emergency_ids=[],
            reviewer_note="Data went stale; rejecting for fresh run.",
            decided_at_utc=T_RESUME_STALE_PAUSE,
        )
        validate_human_decision_against_assignments(reject, ["EMG-1", "EMG-2"], stale, T_PAUSE)

        # Approving an unassigned/unknown emergency ID MUST fail
        approve_bad_id = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.PARTIALLY_APPROVED,
            approved_emergency_ids=["EMG-999"],
            reviewer_note="Invalid emergency.",
            decided_at_utc=T_RESUME_FRESH,
        )
        with self.assertRaises(InvalidHumanApprovalError):
            validate_human_decision_against_assignments(approve_bad_id, ["EMG-1", "EMG-2"], fresh, T_PAUSE)

        # PARTIALLY_APPROVED must be a strict subset
        partial_ok = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.PARTIALLY_APPROVED,
            approved_emergency_ids=["EMG-1"],
            reviewer_note="Approving EMG-1 only; EMG-2 held.",
            decided_at_utc=T_RESUME_FRESH,
        )
        validate_human_decision_against_assignments(partial_ok, ["EMG-1", "EMG-2"], fresh, T_PAUSE)

        partial_not_subset = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.PARTIALLY_APPROVED,
            approved_emergency_ids=["EMG-1", "EMG-2"],
            reviewer_note="All IDs passed as partial.",
            decided_at_utc=T_RESUME_FRESH,
        )
        with self.assertRaises(InvalidHumanApprovalError):
            validate_human_decision_against_assignments(partial_not_subset, ["EMG-1", "EMG-2"], fresh, T_PAUSE)

        # Decision timestamp before pause timestamp MUST fail
        early = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.APPROVED,
            approved_emergency_ids=["EMG-1", "EMG-2"],
            reviewer_note="Clock error.",
            decided_at_utc=T0,
        )
        with self.assertRaises(InvalidHumanApprovalError):
            validate_human_decision_against_assignments(early, ["EMG-1", "EMG-2"], fresh, T_PAUSE)

    def test_05_advisory_ranking_payload_audit_and_final_report_invariants(self) -> None:
        adv = Phase4AdvisoryRankingSummary(
            emergency_id="EMG-1",
            patient_id="P1",
            top_ranked_hospital_id="H002",
            ranked_candidates=[{"hospital_id": "H002", "rank": 1, "total_score": 0.91}],
        )
        self.assertTrue(adv.advisory_only)
        self.assertFalse(adv.overrides_cp_sat_result)
        self.assertFalse(adv.forecast_used_for_ranking)

        audit = NodeAuditEntry(
            node_name="emergency_intelligence",
            status="PASS",
            started_at_utc=T0,
            completed_at_utc=T0 + timedelta(seconds=1),
            duration_ms=1000.0,
            message="Validated 1 request.",
        )
        self.assertEqual(audit.status, "PASS")

        with self.assertRaises(ValidationError):
            NodeAuditEntry(
                node_name="emergency_intelligence",
                status="PASS",
                started_at_utc=T_PAUSE,
                completed_at_utc=T0,
                duration_ms=0.0,
                message="Invalid clock.",
            )

        payload = HumanApprovalPayload(
            workflow_id="WF-001",
            optimization_id="OPT-001",
            pipeline_status="AWAITING_HUMAN_APPROVAL",
            as_of_timestamp_utc=T0,
            paused_at_utc=T_PAUSE,
            max_approval_pause_minutes=15,
            assignable_emergency_ids=["EMG-1"],
            advisory_phase4_rankings=[adv],
        )
        self.assertTrue(payload.requires_human_approval)
        self.assertFalse(payload.automatic_dispatch_performed)

        # Approved final report without human_decision or fresh check MUST fail validation
        with self.assertRaises(ValidationError):
            OrchestratedDispatchReport(
                workflow_id="WF-001",
                optimization_id="OPT-001",
                pipeline_status="APPROVED_FOR_MANUAL_DISPATCH",
                generated_at_utc=T_RESUME_FRESH,
                as_of_timestamp_utc=T0,
                total_submitted_requests=1,
                valid_request_count=1,
                rejected_request_count=0,
                assigned_count=1,
                approved_count=1,
                unassigned_count=0,
                escalation_required=False,
                approved_emergency_ids=["EMG-1"],
            )

        fresh = check_approval_resume_freshness(T0, T_PAUSE, T_RESUME_FRESH, max_approval_pause_minutes=15)
        decision = HumanApprovalDecision(
            reviewer_id="DR-SUP-01",
            decision=HumanApprovalDecisionType.APPROVED,
            approved_emergency_ids=["EMG-1"],
            reviewer_note="Approved after live call.",
            decided_at_utc=T_RESUME_FRESH,
        )
        report = OrchestratedDispatchReport(
            workflow_id="WF-001",
            optimization_id="OPT-001",
            pipeline_status="APPROVED_FOR_MANUAL_DISPATCH",
            source_pipeline_status="RECOMMENDED",
            generated_at_utc=T_RESUME_FRESH,
            as_of_timestamp_utc=T0,
            total_submitted_requests=1,
            valid_request_count=1,
            rejected_request_count=0,
            assigned_count=1,
            approved_count=1,
            unassigned_count=0,
            escalation_required=False,
            approved_emergency_ids=["EMG-1"],
            per_patient_dispatch_summaries=[adv],
            approval_freshness_check=fresh,
            human_decision=decision,
            node_audit_log=[audit],
        )
        reloaded = OrchestratedDispatchReport.model_validate_json(
            json.dumps(report.model_dump(mode="json"))
        )
        self.assertEqual(reloaded, report)
        self.assertFalse(reloaded.automatic_dispatch_performed)
        self.assertFalse(reloaded.llm_used_for_clinical_decisions)


if __name__ == "__main__":
    unittest.main(verbosity=2)
