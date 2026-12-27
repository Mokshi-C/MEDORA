"""Phase 5 Step 5.7 tests: End-to-End Batch Integration Pipeline & CLI.

Cleanly separated into:
1. ``TestEndToEndPipelinePurePython`` — Zero OR-Tools DLL dependency; uses an
   injected deterministic ``solver_fn`` so every orchestration, quarantine,
   escalation, failure-injection, persistence, and CLI path runs locally.
2. ``TestEndToEndPipelineORTools`` — Runs the full real Phase 3 -> 4 -> 5
   OR-Tools CP-SAT pipeline in Google Colab (auto-skipped locally if blocked
   by Windows Application Control ``WinError 4551``).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_optimization_engine.escalation import EscalationPriority
from resource_optimization_engine.pipeline import (
    BatchDispatchRecommendationReport,
    load_batch_recommendation_report,
    run_batch_dispatch_pipeline,
    save_batch_recommendation_report,
)
from resource_optimization_engine.resource_constraints import RESOURCE_NAMES, ResourceConstraintReport
from resource_optimization_engine.schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    ResourceUtilization,
    SolverStatus,
    UnassignedPatient,
)

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
FIXED_GEN_TS = datetime(2025, 6, 29, 20, 0, 10, tzinfo=timezone.utc)

# Probe OR-Tools availability without breaking local pure-Python tests.
_ORTOOLS_ERROR = None
try:
    from resource_optimization_engine.solver import solve_optimization as _real_solve
except Exception as exc:  # pragma: no cover - triggered under Windows App Control
    _ORTOOLS_ERROR = exc


def _pat_dict(eid: str, pid: str, severity: str = "high", **overrides):
    data = {
        "patient_id": pid,
        "emergency_id": eid,
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": severity,
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-CARD-01",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _build_stub_utilization(c_report: ResourceConstraintReport, assigned_pairs: dict[str, str]):
    alloc = {h.hospital_id: {r: 0 for r in RESOURCE_NAMES} for h in c_report.hospital_capacity_constraints}
    counts = {h.hospital_id: 0 for h in c_report.hospital_capacity_constraints}
    p_map = {p.emergency_id: p for p in c_report.patient_eligibility_constraints}
    for eid, hid in assigned_pairs.items():
        counts[hid] += 1
        for r in RESOURCE_NAMES:
            alloc[hid][r] += p_map[eid].resource_demands[r]

    def ru(avail: int, used: int) -> ResourceUtilization:
        return ResourceUtilization(
            available=avail,
            allocated=used,
            remaining=avail - used,
            utilization_ratio=round(used / avail, 4) if avail > 0 else 0.0,
        )

    out = []
    for h in sorted(c_report.hospital_capacity_constraints, key=lambda item: item.hospital_id):
        a = alloc[h.hospital_id]
        out.append(
            HospitalResourceUtilization(
                hospital_id=h.hospital_id,
                operating_status=h.operating_status,  # type: ignore[arg-type]
                assigned_patient_count=counts[h.hospital_id],
                general_beds=ru(h.capacities["general_beds"], a["general_beds"]),
                icu_beds=ru(h.capacities["icu_beds"], a["icu_beds"]),
                emergency_beds=ru(h.capacities["emergency_beds"], a["emergency_beds"]),
                ventilators=ru(h.capacities["ventilators"], a["ventilators"]),
                doctors=ru(h.capacities["doctors"], a["doctors"]),
                nurses=ru(h.capacities["nurses"], a["nurses"]),
                emergency_teams=ru(h.capacities["emergency_teams"], a["emergency_teams"]),
                cardiologists=ru(h.capacities["cardiologists_on_duty"], a["cardiologists_on_duty"]),
                neurologists=ru(h.capacities["neurologists_on_duty"], a["neurologists_on_duty"]),
                orthopaedic_specialists=ru(h.capacities["orthopaedic_specialists_on_duty"], a["orthopaedic_specialists_on_duty"]),
                trauma_specialists=ru(h.capacities["trauma_specialists_on_duty"], a["trauma_specialists_on_duty"]),
            )
        )
    return out


def _stub_solver(assign_first_k: int | None = None, status: OptimizationStatus = OptimizationStatus.OPTIMAL):
    """Deterministic pure-Python stub solver respecting feasibility & capacities."""
    def _solve(req: OptimizationRequest, c_rep: ResourceConstraintReport) -> OptimizationResult:
        if status == OptimizationStatus.SOLVER_TIMEOUT:
            return OptimizationResult(
                optimization_id=req.optimization_id,
                optimization_status=OptimizationStatus.SOLVER_TIMEOUT,
                solver_status=SolverStatus.UNKNOWN,
                objective_value=None,
                patient_assignments=[],
                unassigned_patients=[
                    UnassignedPatient(
                        patient_id=p.patient_id,
                        emergency_id=p.emergency_id,
                        clinician_confirmed_severity=p.clinician_confirmed_severity,
                        reasons=["SOLVER_TIMEOUT"],
                    )
                    for p in req.patients
                ],
                hospital_resource_utilization=_build_stub_utilization(c_rep, {}),
                constraint_validation_summary=ConstraintValidationSummary(
                    all_constraints_satisfied=True,
                    no_over_allocation=True,
                    only_compatible_assignments=True,
                    no_unavailable_hospital_assignments=True,
                    limited_capacity_restrictions_respected=True,
                    no_duplicate_patient_assignments=True,
                ),
                generated_timestamp_utc=FIXED_GEN_TS,
            )

        pat_map = {p.emergency_id: p for p in req.patients}
        h_map = {h.hospital_id: h for h in c_rep.hospital_capacity_constraints}
        remaining = {h.hospital_id: dict(h.capacities) for h in c_rep.hospital_capacity_constraints}
        assigned_pairs: dict[str, str] = {}
        assignments: list[PatientAssignment] = []
        unassigned: list[UnassignedPatient] = []

        for idx, p_c in enumerate(c_rep.patient_eligibility_constraints):
            pat = pat_map[p_c.emergency_id]
            picked = None
            if assign_first_k is None or idx < assign_first_k:
                for hid in p_c.feasible_hospital_ids:
                    if all(remaining[hid][r] >= p_c.resource_demands[r] for r in RESOURCE_NAMES):
                        picked = hid
                        break
            if picked is not None:
                assigned_pairs[p_c.emergency_id] = picked
                for r in RESOURCE_NAMES:
                    remaining[picked][r] -= p_c.resource_demands[r]
                tc = pat.travel_cost_map()[picked]
                assignments.append(
                    PatientAssignment(
                        patient_id=pat.patient_id,
                        emergency_id=pat.emergency_id,
                        assigned_hospital_id=picked,
                        operating_status=h_map[picked].operating_status,  # type: ignore[arg-type]
                        required_bed_type=pat.required_bed_type,
                        uses_icu=p_c.resource_demands["icu_beds"] > 0,
                        uses_ventilator=p_c.resource_demands["ventilators"] > 0,
                        distance_km=tc.distance_km,
                        travel_cost=tc.travel_cost,
                    )
                )
            else:
                unassigned.append(
                    UnassignedPatient(
                        patient_id=pat.patient_id,
                        emergency_id=pat.emergency_id,
                        clinician_confirmed_severity=pat.clinician_confirmed_severity,
                        reasons=["STUB_UNASSIGNED"],
                    )
                )

        return OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=status,
            solver_status=SolverStatus.OPTIMAL if status == OptimizationStatus.OPTIMAL else SolverStatus.FEASIBLE,
            objective_value=round(sum(a.travel_cost for a in assignments), 4),
            patient_assignments=assignments,
            unassigned_patients=unassigned,
            hospital_resource_utilization=_build_stub_utilization(c_rep, assigned_pairs),
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc=FIXED_GEN_TS,
        )

    return _solve


class TestEndToEndPipelinePurePython(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))

    def test_01_happy_path_all_seven_stages_and_safety_flags(self) -> None:
        reqs = [
            _pat_dict("EMG-1", "PAT-1", severity="critical"),
            _pat_dict(
                "EMG-2",
                "PAT-2",
                severity="moderate",
                emergency_category="orthopaedic",
                required_specialty="orthopaedics",
                requires_icu=False,
                requires_ventilator=False,
                required_bed_type="general",
            ),
        ]
        report = run_batch_dispatch_pipeline(
            optimization_id="OPT-E2E-001",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(report.pipeline_status, "RECOMMENDED")
        self.assertEqual(len(report.stage_outcomes), 7)
        self.assertTrue(all(s.status == "PASS" for s in report.stage_outcomes))
        self.assertEqual(report.valid_request_count, 2)
        self.assertEqual(report.rejected_request_count, 0)
        self.assertEqual(report.assigned_count, 2)
        self.assertEqual(report.unassigned_count, 0)
        self.assertIsNotNone(report.optimization_request)
        self.assertIsNotNone(report.constraint_report)
        self.assertIsNotNone(report.optimization_result)
        self.assertIsNotNone(report.conflict_report)
        self.assertIsNotNone(report.escalation_report)
        self.assertIsNotNone(report.provenance)
        self.assertIsNotNone(report.freshness)
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertTrue(report.requires_human_approval)
        self.assertFalse(report.bed_reserved)
        self.assertFalse(report.ambulance_dispatched)
        self.assertFalse(report.forecast_used_as_capacity)
        self.assertTrue(report.is_synthetic_data)
        self.assertFalse(report.is_live_hospital_data)

    def test_02_mixed_valid_invalid_and_duplicate_requests_quarantined(self) -> None:
        reqs = [
            _pat_dict("EMG-OK", "PAT-1", severity="high"),
            _pat_dict("EMG-BAD", "PAT-2", confirmed_by_clinician_id="LLM"),  # Invalid AI clinician
            _pat_dict("EMG-OK", "PAT-1", severity="high"),  # Duplicate emergency_id
            _pat_dict("EMG-NAIVE", "PAT-3", request_timestamp_utc="2025-06-29 20:00:00"),  # Naive ts
        ]
        report = run_batch_dispatch_pipeline(
            optimization_id="OPT-E2E-MIXED",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(report.pipeline_status, "PARTIAL_RECOMMENDED_WITH_ESCALATION")
        self.assertEqual(report.total_submitted_requests, 4)
        self.assertEqual(report.valid_request_count, 1)
        self.assertEqual(report.rejected_request_count, 3)
        self.assertEqual(report.assigned_count, 1)
        self.assertTrue(report.escalation_required)
        codes = {r.reason_code for r in report.rejected_requests}
        self.assertEqual(codes, {"INVALID_PATIENT_REQUEST", "DUPLICATE_EMERGENCY_ID"})

    def test_03_all_invalid_and_empty_batches_fail_closed(self) -> None:
        r_empty = run_batch_dispatch_pipeline(
            optimization_id="OPT-EMPTY",
            raw_requests=[],
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(r_empty.pipeline_status, "INVALID_BATCH")
        self.assertEqual(r_empty.assigned_count, 0)
        self.assertTrue(r_empty.escalation_required)

        r_bad = run_batch_dispatch_pipeline(
            optimization_id="OPT-ALLBAD",
            raw_requests=[_pat_dict("EMG-X", "P1", confirmed_by_clinician_id="auto")],
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(r_bad.pipeline_status, "INVALID_BATCH")
        self.assertEqual(r_bad.rejected_request_count, 1)
        self.assertEqual(r_bad.assigned_count, 0)
        self.assertTrue(r_bad.escalation_required)

    def test_04_stale_phase3_report_escalated(self) -> None:
        reqs = [_pat_dict("EMG-STALE", "PAT-1", request_timestamp_utc="2025-06-29T22:00:00Z")]
        report = run_batch_dispatch_pipeline(
            optimization_id="OPT-STALE",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(report.pipeline_status, "DATA_STALE_ESCALATED")
        self.assertEqual(report.assigned_count, 0)
        self.assertTrue(report.escalation_required)
        self.assertEqual(report.stage_outcomes[1].status, "FAILED")

    def test_05_partial_assignment_and_critical_patient_p1_escalation(self) -> None:
        reqs = [
            _pat_dict("EMG-1", "PAT-1", severity="critical"),
            _pat_dict("EMG-2", "PAT-2", severity="critical"),
        ]
        report = run_batch_dispatch_pipeline(
            optimization_id="OPT-PARTIAL",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(assign_first_k=1),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(report.pipeline_status, "PARTIAL_RECOMMENDED_WITH_ESCALATION")
        self.assertEqual(report.assigned_count, 1)
        self.assertEqual(report.unassigned_count, 1)
        self.assertTrue(report.escalation_required)
        assert report.escalation_report is not None
        self.assertEqual(report.escalation_report.total_unassigned, 1)
        esc = report.escalation_report.escalation_records[0]
        self.assertEqual(esc.priority, EscalationPriority.P1_IMMEDIATE)
        for alt in esc.alternative_compatible_hospitals:
            self.assertNotIn(alt.hospital_id, ("H017", "H043"))
            self.assertFalse(alt.can_auto_assign)

    def test_06_solver_timeout_and_component_failure_preserve_audit(self) -> None:
        reqs = [_pat_dict("EMG-TO", "PAT-1", severity="critical")]
        r_timeout = run_batch_dispatch_pipeline(
            optimization_id="OPT-TIMEOUT",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(status=OptimizationStatus.SOLVER_TIMEOUT),
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(r_timeout.pipeline_status, "SOLVER_TIMEOUT_ESCALATED")
        self.assertEqual(r_timeout.assigned_count, 0)
        self.assertTrue(r_timeout.escalation_required)
        self.assertIsNotNone(r_timeout.constraint_report)
        self.assertIsNotNone(r_timeout.escalation_report)

        def boom(_req, _c_rep):
            raise RuntimeError("synthetic solver crash")

        r_fail = run_batch_dispatch_pipeline(
            optimization_id="OPT-BOOM",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=boom,
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertEqual(r_fail.pipeline_status, "COMPONENT_FAILURE_ESCALATED")
        self.assertTrue(r_fail.escalation_required)
        # Earlier stage audit artifacts MUST still be preserved!
        self.assertIsNotNone(r_fail.provenance)
        self.assertIsNotNone(r_fail.freshness)
        self.assertIsNotNone(r_fail.optimization_request)
        self.assertIsNotNone(r_fail.constraint_report)
        self.assertEqual(r_fail.stage_outcomes[-1].status, "FAILED")

    def test_07_json_persistence_and_mediflow_output_write_guard(self) -> None:
        reqs = [_pat_dict("EMG-SAVE", "PAT-1")]
        report = run_batch_dispatch_pipeline(
            optimization_id="OPT-SAVE",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_stub_solver(),
            generated_at_utc=FIXED_GEN_TS,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out" / "batch_report.json"
            saved = save_batch_recommendation_report(report, out_path)
            reloaded = load_batch_recommendation_report(saved)
            self.assertEqual(reloaded, report)

            bad = Path(tmp) / "bad.json"
            bad.write_text('{"invalid": true}', encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_batch_recommendation_report(bad)

            with self.assertRaises(ValueError):
                save_batch_recommendation_report(
                    report,
                    PROJECT_ROOT / "mediflow_output" / "should_not_write.json",
                )

    def test_08_cli_execution_with_stubbed_solver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "batch_requests.json"
            out_path = Path(tmp) / "batch_out.json"
            req_path.write_text(
                json.dumps([_pat_dict("EMG-CLI-1", "PAT-1")]),
                encoding="utf-8",
            )
            # Invoke CLI module main() via python -c with stubbed solver so CLI works without OR-Tools DLLs locally.
            with patch(
                "resource_optimization_engine.pipeline._default_solver_fn",
                side_effect=_stub_solver(),
            ), patch(
                "sys.argv",
                [
                    "cli",
                    "--optimization-id", "OPT-CLI-1",
                    "--requests", str(req_path),
                    "--report", str(REPORT_JSON_PATH),
                    "--output", str(out_path),
                    "--print-summary",
                ],
            ):
                from resource_optimization_engine.cli import main as cli_main
                cli_main()
            self.assertTrue(out_path.is_file())
            parsed = BatchDispatchRecommendationReport.model_validate_json(
                out_path.read_text(encoding="utf-8")
            )
            self.assertEqual(parsed.optimization_id, "OPT-CLI-1")
            self.assertEqual(parsed.pipeline_status, "RECOMMENDED")
            self.assertFalse(parsed.automatic_dispatch_performed)
            self.assertTrue(parsed.requires_human_approval)


@unittest.skipIf(_ORTOOLS_ERROR is not None, f"OR-Tools unavailable locally: {_ORTOOLS_ERROR}")
class TestEndToEndPipelineORTools(unittest.TestCase):
    """Full end-to-end tests using real Google OR-Tools CP-SAT (run in Google Colab)."""

    @classmethod
    def setUpClass(cls) -> None:
        if not REPORT_JSON_PATH.is_file():
            raise unittest.SkipTest("hospital_intelligence_report.json not found.")
        cls.raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))

    def test_09_real_ortools_diverse_multi_patient_batch_and_determinism(self) -> None:
        reqs = [
            _pat_dict("EMG-R1", "P1", severity="critical"),
            _pat_dict("EMG-R2", "P2", severity="high", emergency_category="trauma", required_specialty="trauma_care", requires_icu=False, requires_ventilator=False, required_bed_type="emergency"),
            _pat_dict("EMG-R3", "P1", severity="moderate", emergency_category="orthopaedic", required_specialty="orthopaedics", requires_icu=False, requires_ventilator=False, required_bed_type="general"),
            _pat_dict("EMG-R4", "P4", severity="high", emergency_category="neurological", required_specialty="neurology", requires_icu=True, requires_ventilator=False, required_bed_type="icu"),
            _pat_dict("EMG-R5", "P5", severity="low", emergency_category="general_emergency", required_specialty="emergency_care", requires_icu=False, requires_ventilator=False, required_bed_type="general"),
        ]
        r1 = run_batch_dispatch_pipeline(
            optimization_id="OPT-E2E-REAL",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_real_solve,
            generated_at_utc=FIXED_GEN_TS,
        )
        r2 = run_batch_dispatch_pipeline(
            optimization_id="OPT-E2E-REAL",
            raw_requests=reqs,
            report_source=self.raw_report,
            solver_fn=_real_solve,
            generated_at_utc=FIXED_GEN_TS,
        )
        self.assertIn(r1.pipeline_status, ("RECOMMENDED", "PARTIAL_RECOMMENDED_WITH_ESCALATION"))
        self.assertEqual(r1.assigned_count + r1.unassigned_count, 5)
        assert r1.optimization_result is not None
        self.assertTrue(r1.optimization_result.constraint_validation_summary.all_constraints_satisfied)
        self.assertTrue(r1.optimization_result.constraint_validation_summary.no_over_allocation)
        self.assertTrue(r1.optimization_result.constraint_validation_summary.no_unavailable_hospital_assignments)
        for asn in r1.final_assignments:
            self.assertNotIn(asn.assigned_hospital_id, ("H017", "H043"))
        self.assertEqual(r1.final_assignments, r2.final_assignments)
        self.assertFalse(r1.automatic_dispatch_performed)
        self.assertTrue(r1.requires_human_approval)

    def test_10_real_ortools_cli_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            req_path = Path(tmp) / "reqs.json"
            out_path = Path(tmp) / "out.json"
            req_path.write_text(json.dumps([_pat_dict("EMG-SUB-1", "P1")]), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "resource_optimization_engine.cli",
                    "--optimization-id", "OPT-SUB-1",
                    "--requests", str(req_path),
                    "--report", str(REPORT_JSON_PATH),
                    "--output", str(out_path),
                    "--print-summary",
                ],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"CLI failed: {proc.stderr}")
            parsed = load_batch_recommendation_report(out_path)
            self.assertEqual(parsed.optimization_id, "OPT-SUB-1")
            self.assertIn(parsed.pipeline_status, ("RECOMMENDED", "PARTIAL_RECOMMENDED_WITH_ESCALATION"))
            self.assertFalse(parsed.automatic_dispatch_performed)
            self.assertTrue(parsed.requires_human_approval)


if __name__ == "__main__":
    unittest.main(verbosity=2)
