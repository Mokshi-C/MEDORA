"""Phase 9: Integration Contract, OpenAPI 3.1.0 & Reference Adapter Tests."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from integration_contract import (
    AIErrorCode,
    APIResponseEnvelope,
    BatchDispatchOptimizationRequest,
    CONTRACT_VERSION,
    ContractSafetyFlags,
    DynamicReplanningRequest,
    ERROR_HTTP_STATUS_MAP,
    EscalationActionRequest,
    HospitalIntelligenceQueryRequest,
    MediFlowAIEngineAdapter,
    SingleDispatchRecommendationRequest,
    WorkflowStartRequest,
    build_openapi_spec,
    export_openapi_spec,
)
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from mediflow_orchestrator.tests.test_workflow import _stub_solver
from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.escalation import (
    EscalationStatus,
    build_escalation_report,
)
from resource_optimization_engine.resource_constraints import build_resource_constraints

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)


def _pat_dict(eid: str, pid: str = "P1", **overrides: Any) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "patient_id": pid,
        "emergency_id": eid,
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-01",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    d.update(overrides)
    return d


class TestPhase9IntegrationContract(unittest.TestCase):
    """Validates Phase 9 DTOs, OpenAPI spec, error catalog, and reference adapter."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
        cls.base_report = HospitalIntelligenceReport.model_validate(cls.raw_report)

    def test_01_safety_flags_and_error_catalog_locked(self) -> None:
        flags = ContractSafetyFlags()
        self.assertTrue(flags.requires_human_approval)
        self.assertFalse(flags.automatic_dispatch_performed)
        self.assertFalse(flags.forecast_used_as_capacity)
        self.assertTrue(flags.is_synthetic_data)
        self.assertFalse(flags.is_live_hospital_data)

        # Reject tampering with safety invariants
        with self.assertRaises(ValidationError):
            ContractSafetyFlags.model_validate({"automatic_dispatch_performed": True})
        with self.assertRaises(ValidationError):
            ContractSafetyFlags.model_validate({"requires_human_approval": False})

        # Every AIErrorCode has an HTTP status mapping
        self.assertEqual(set(AIErrorCode), set(ERROR_HTTP_STATUS_MAP.keys()))
        for code, status in ERROR_HTTP_STATUS_MAP.items():
            self.assertTrue(200 <= status <= 599, f"Invalid HTTP status for {code}: {status}")

    def test_02_openapi_spec_valid_and_export_guard(self) -> None:
        spec = build_openapi_spec()
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertEqual(spec["info"]["version"], CONTRACT_VERSION)
        expected_paths = {
            "/health",
            "/ai/hospital-intelligence",
            "/ai/dispatch/recommend",
            "/ai/optimization/batch",
            "/ai/workflows/start",
            "/ai/workflows/{workflow_id}/approve",
            "/ai/replanning/evaluate",
            "/ai/escalations/{emergency_id}/actions",
        }
        self.assertEqual(set(spec["paths"].keys()), expected_paths)
        # Ensure JSON serializable
        json.dumps(spec)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "openapi.json"
            saved = export_openapi_spec(out)
            loaded = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(loaded["openapi"], "3.1.0")

            with self.assertRaises(ValueError):
                export_openapi_spec(PROJECT_ROOT / "mediflow_output" / "bad_openapi.json")

    def test_03_adapter_health_p3_p4_p5_p7_and_escalation_action(self) -> None:
        adapter = MediFlowAIEngineAdapter(solver_fn=_stub_solver())

        # 1. Health check
        hp = adapter.health_check(correlation_id="corr-1")
        self.assertEqual(hp.status, "OK")
        self.assertEqual(hp.correlation_id, "corr-1")
        assert hp.data is not None
        self.assertTrue(hp.data.synthetic_data_only)

        # 2. Phase 3 hospital intelligence via pre-generated JSON report
        p3 = adapter.get_hospital_intelligence(
            HospitalIntelligenceQueryRequest(as_of_timestamp_utc=T0),
            report_source_path=REPORT_JSON_PATH,
        )
        self.assertEqual(p3.status, "OK")
        assert p3.data is not None
        self.assertEqual(len(p3.data.report.hospitals), 50)

        # 3. Phase 4 single-patient dispatch recommendation
        pat = PatientDispatchRequest.model_validate(_pat_dict("EMG-AD-1", "P1"))
        p4 = adapter.recommend_single_dispatch(
            SingleDispatchRecommendationRequest(
                patient_request=pat,
                report_source_path=str(REPORT_JSON_PATH),
            )
        )
        self.assertIn(p4.status, ("OK", "ESCALATED"))
        assert p4.data is not None
        self.assertFalse(p4.data.recommendation.automatic_dispatch_performed)
        self.assertTrue(p4.data.recommendation.requires_human_approval)

        # 4. Phase 5 batch optimization (stubbed solver locally)
        p5 = adapter.run_batch_optimization(
            BatchDispatchOptimizationRequest(
                optimization_id="OPT-AD-BATCH-1",
                requests=[_pat_dict("EMG-AD-B1", "P1"), _pat_dict("EMG-AD-B2", "P2")],
                report_source_path=str(REPORT_JSON_PATH),
                as_of_timestamp_utc=T0,
            )
        )
        self.assertIn(p5.status, ("OK", "ESCALATED"))
        assert p5.data is not None
        self.assertEqual(p5.data.report.assigned_count, 2)

        # 5. Phase 7 dynamic replanning (no changes -> NO_REOPTIMIZATION_NEEDED)
        p7 = adapter.evaluate_dynamic_replanning(
            DynamicReplanningRequest(
                previous_optimization_id="OPT-AD-BATCH-1",
                previous_report=self.base_report,
                updated_report=self.base_report,
                previous_requests=[pat],
                current_requests=[pat],
                reference_timestamp_utc=T0,
            )
        )
        self.assertEqual(p7.status, "OK")
        assert p7.data is not None
        self.assertEqual(p7.data.result.status, "NO_REOPTIMIZATION_NEEDED")

        # 6. Phase 5.6 human escalation action (verifies REAL signature!)
        p_u1 = PatientDispatchRequest.model_validate(_pat_dict("EMG-U1", "P1"))
        p_u2 = PatientDispatchRequest.model_validate(_pat_dict("EMG-U2", "P2"))
        opt_req = build_optimization_request_from_phase4("OPT-ESC-AD", [p_u1, p_u2], self.base_report, request_timestamp_utc=T0)
        c_rep = build_resource_constraints(opt_req)
        res = _stub_solver(assign_first_k=1)(opt_req, c_rep)
        conflict = analyze_resource_conflicts(opt_req, c_rep, res)
        esc_rep = build_escalation_report(opt_req, c_rep, res, conflict, generated_at_utc=T0)
        rec = esc_rep.escalation_records[0]

        esc_resp = adapter.apply_escalation_action(
            EscalationActionRequest(
                record=rec,
                new_status=EscalationStatus.ACKNOWLEDGED,
                reviewer_id="DR-SUP-99",
                reviewer_note="Acknowledged unassigned critical emergency.",
                timestamp_utc=T0 + timedelta(minutes=2),
            )
        )
        self.assertEqual(esc_resp.status, "OK")
        assert esc_resp.data is not None
        self.assertEqual(esc_resp.data.updated_record.escalation_status, EscalationStatus.ACKNOWLEDGED)

    def test_04_request_dtos_reject_ai_reviewers_and_naive_timestamps(self) -> None:
        p_u1 = PatientDispatchRequest.model_validate(_pat_dict("EMG-U1", "P1"))
        opt_req = build_optimization_request_from_phase4("OPT-ESC-BAD", [p_u1], self.base_report, request_timestamp_utc=T0)
        c_rep = build_resource_constraints(opt_req)
        res = _stub_solver(assign_first_k=0)(opt_req, c_rep)
        conflict = analyze_resource_conflicts(opt_req, c_rep, res)
        esc_rep = build_escalation_report(opt_req, c_rep, res, conflict, generated_at_utc=T0)
        rec = esc_rep.escalation_records[0]

        with self.assertRaises(ValidationError):
            EscalationActionRequest(
                record=rec,
                new_status=EscalationStatus.ACKNOWLEDGED,
                reviewer_id="LLM",
                reviewer_note="AI attempt.",
                timestamp_utc=T0 + timedelta(minutes=1),
            )

        with self.assertRaises(ValidationError):
            HospitalIntelligenceQueryRequest(as_of_timestamp_utc=datetime(2025, 6, 29, 20, 0, 0))

        with self.assertRaises(ValidationError):
            WorkflowStartRequest(
                workflow_id="WF-BAD",
                optimization_id="OPT-BAD",
                raw_requests=[],
            )

        env = APIResponseEnvelope(status="OK", data={"ok": True})
        self.assertEqual(env.contract_version, CONTRACT_VERSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
