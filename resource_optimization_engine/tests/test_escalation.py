"""Pure-Python unit tests for Phase 5 Step 5.6 (Unassigned Patient Escalation).

Zero OR-Tools dependency — executes completely locally and in Google Colab.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.escalation import (
    EscalationError,
    EscalationPriority,
    EscalationReport,
    EscalationStatus,
    InvalidEscalationTransitionError,
    UnauthorizedReviewerError,
    build_escalation_report,
    load_escalation_report,
    record_human_escalation_action,
    save_escalation_report,
)
from resource_optimization_engine.resource_constraints import build_resource_constraints
from resource_optimization_engine.schemas import (
    ConstraintValidationSummary,
    HospitalResourceUtilization,
    OptimizationRequest,
    OptimizationResult,
    OptimizationStatus,
    PatientAssignment,
    SolverStatus,
    UnassignedPatient,
)

FIXED_TS = datetime(2025, 6, 29, 20, 0, 5, tzinfo=timezone.utc)


def _hosp(hid: str, **overrides):
    data = {
        "hospital_id": hid,
        "operating_status": "Operational",
        "available_general_beds": 4,
        "available_icu_beds": 2,
        "available_emergency_beds": 2,
        "available_ventilators": 1,
        "available_doctors": 4,
        "available_nurses": 8,
        "available_emergency_teams": 2,
        "available_specialists": {
            "cardiologists_on_duty": 2,
            "neurologists_on_duty": 1,
            "orthopaedic_specialists_on_duty": 1,
            "trauma_specialists_on_duty": 1,
        },
        "dispatch_capacity_factor": 1.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    data.update(overrides)
    return data


def _limited_hosp(hid: str = "H006", **overrides):
    data = {
        "operating_status": "Temporarily Limited",
        "dispatch_capacity_factor": 0.5,
        "available_icu_beds": 1,
        "available_ventilators": 1,
    }
    data.update(overrides)
    return _hosp(hid, **data)


def _unavail_hosp(hid: str = "H017"):
    return {
        "hospital_id": hid,
        "operating_status": "Completely Unavailable",
        "available_general_beds": 0,
        "available_icu_beds": 0,
        "available_emergency_beds": 0,
        "available_ventilators": 0,
        "available_doctors": 0,
        "available_nurses": 0,
        "available_emergency_teams": 0,
        "available_specialists": {},
        "dispatch_capacity_factor": 0.0,
        "resource_timestamp_utc": "2025-06-29T20:00:00Z",
    }


def _pat(eid: str, pid: str, severity: str, compat: list[str], costs: dict[str, float], **overrides):
    data = {
        "patient_id": pid,
        "emergency_id": eid,
        "clinician_confirmed_severity": severity,
        "confirmed_by_clinician_id": "DR-ER-01",
        "required_specialty": "cardiology",
        "required_bed_type": "icu",
        "requires_icu": True,
        "requires_ventilator": True,
        "compatible_hospital_ids": compat,
        "hospital_travel_costs": [
            {"hospital_id": hid, "distance_km": float(costs[hid]), "travel_cost": float(costs[hid])}
            for hid in compat
        ],
    }
    data.update(overrides)
    return data


def _ru(avail: int, alloc: int) -> dict:
    rem = avail - alloc
    return {
        "available": avail,
        "allocated": alloc,
        "remaining": rem,
        "utilization_ratio": round(alloc / avail, 4) if avail > 0 else 0.0,
    }


def _util(hid: str, status: str, assigned: int, icu: tuple[int, int], vent: tuple[int, int], neuro: tuple[int, int] = (0, 0)):
    return HospitalResourceUtilization(
        hospital_id=hid,
        operating_status=status,
        assigned_patient_count=assigned,
        general_beds=_ru(4, 0) if status != "Completely Unavailable" else _ru(0, 0),
        icu_beds=_ru(*icu),
        emergency_beds=_ru(2, 0) if status != "Completely Unavailable" else _ru(0, 0),
        ventilators=_ru(*vent),
        doctors=_ru(4, 0) if status != "Completely Unavailable" else _ru(0, 0),
        nurses=_ru(8, 0) if status != "Completely Unavailable" else _ru(0, 0),
        emergency_teams=_ru(2, 0) if status != "Completely Unavailable" else _ru(0, 0),
        cardiologists=_ru(2, assigned) if status != "Completely Unavailable" else _ru(0, 0),
        neurologists=_ru(*neuro),
        orthopaedic_specialists=_ru(1, 0) if status != "Completely Unavailable" else _ru(0, 0),
        trauma_specialists=_ru(1, 0) if status != "Completely Unavailable" else _ru(0, 0),
    )


class TestUnassignedPatientEscalation(unittest.TestCase):
    def _build_mixed_scenario(self):
        req = OptimizationRequest.model_validate({
            "optimization_id": "OPT-ESC-001",
            "patients": [
                _pat("EMG-LOW", "P4", "low", ["H002", "H006"], {"H002": 10.0, "H006": 15.0}),
                _pat("EMG-CRIT", "P1", "critical", ["H002", "H006"], {"H002": 5.0, "H006": 12.0}),
                _pat("EMG-MOD", "P3", "moderate", ["H002"], {"H002": 8.0}),
                _pat("EMG-HIGH", "P2", "high", ["H002", "H006"], {"H002": 6.0, "H006": 11.0}),
                _pat("EMG-WIN", "P0", "critical", ["H002"], {"H002": 2.0}),
            ],
            "hospitals": [
                _hosp("H002", available_icu_beds=2, available_ventilators=1, available_specialists={"cardiologists_on_duty": 2, "neurologists_on_duty": 0, "orthopaedic_specialists_on_duty": 1, "trauma_specialists_on_duty": 1}),
                _limited_hosp("H006", available_icu_beds=1, available_ventilators=1),
                _unavail_hosp("H017"),
            ],
            "request_timestamp_utc": "2025-06-29T20:00:00Z",
        })
        c_rep = build_resource_constraints(req)
        result = OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=OptimizationStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
            objective_value=2.0,
            patient_assignments=[
                PatientAssignment(
                    patient_id="P0",
                    emergency_id="EMG-WIN",
                    assigned_hospital_id="H002",
                    operating_status="Operational",
                    required_bed_type="icu",
                    uses_icu=True,
                    uses_ventilator=True,
                    distance_km=2.0,
                    travel_cost=2.0,
                )
            ],
            unassigned_patients=[
                UnassignedPatient(patient_id="P4", emergency_id="EMG-LOW", clinician_confirmed_severity="low", reasons=["CONFLICT"]),
                UnassignedPatient(patient_id="P1", emergency_id="EMG-CRIT", clinician_confirmed_severity="critical", reasons=["CONFLICT"]),
                UnassignedPatient(patient_id="P3", emergency_id="EMG-MOD", clinician_confirmed_severity="moderate", reasons=["CONFLICT"]),
                UnassignedPatient(patient_id="P2", emergency_id="EMG-HIGH", clinician_confirmed_severity="high", reasons=["CONFLICT"]),
            ],
            hospital_resource_utilization=[
                _util("H002", "Operational", 1, icu=(2, 1), vent=(1, 1), neuro=(0, 0)),
                _util("H006", "Temporarily Limited", 0, icu=(1, 1), vent=(1, 1), neuro=(1, 0)),
                _util("H017", "Completely Unavailable", 0, icu=(0, 0), vent=(0, 0), neuro=(0, 0)),
            ],
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc=FIXED_TS,
        )
        conflict = analyze_resource_conflicts(req, c_rep, result)
        return req, c_rep, result, conflict

    def test_01_priority_ordering_rejection_reasons_and_alternatives(self) -> None:
        req, c_rep, result, conflict = self._build_mixed_scenario()
        report = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)

        self.assertTrue(report.escalation_required)
        self.assertEqual(report.total_unassigned, 4)
        self.assertEqual(
            [r.emergency_id for r in report.escalation_records],
            ["EMG-CRIT", "EMG-HIGH", "EMG-MOD", "EMG-LOW"],
        )
        self.assertEqual(
            [r.priority for r in report.escalation_records],
            [
                EscalationPriority.P1_IMMEDIATE,
                EscalationPriority.P2_URGENT,
                EscalationPriority.P3_SUPERVISOR_REVIEW,
                EscalationPriority.P4_QUEUE_REASSESS,
            ],
        )

        crit = report.escalation_records[0]
        self.assertEqual(crit.escalation_status, EscalationStatus.PENDING_HUMAN_REVIEW)
        self.assertEqual(crit.attribution_status, "ATTRIBUTED")
        self.assertTrue(any("P1_IMMEDIATE_MEDICAL_CONTROL" in a for a in crit.recommended_actions))
        # Unified rejection reasons include pre-solve H017 unavailable + post-solve H002 ventilator bottleneck.
        self.assertIn("H017", crit.hospital_rejection_reasons)
        self.assertTrue(any("BOTTLENECK:H002:ventilators" in x for x in crit.hospital_rejection_reasons["H002"]))

        # Alternatives strictly exclude Completely Unavailable (H017), keep can_auto_assign=False,
        # and order Operational (H002) before Temporarily Limited (H006).
        alt_ids = [a.hospital_id for a in crit.alternative_compatible_hospitals]
        self.assertEqual(alt_ids, ["H002", "H006"])
        self.assertNotIn("H017", alt_ids)
        for alt in crit.alternative_compatible_hospitals:
            self.assertFalse(alt.can_auto_assign)
            self.assertEqual(alt.review_status, "NOT_CURRENTLY_AVAILABLE_HUMAN_REVIEW_ONLY")
        self.assertTrue(crit.alternative_compatible_hospitals[1].is_restricted)
        self.assertEqual(crit.alternative_compatible_hospitals[0].shortfalls[0].resource_state, "EXHAUSTED")

        # Safety invariants
        self.assertFalse(report.automatic_dispatch_performed)
        self.assertTrue(report.requires_human_approval)
        self.assertFalse(report.bed_reserved)
        self.assertFalse(report.ambulance_dispatched)
        self.assertFalse(report.forecast_used_as_capacity)

        # Determinism check
        report2 = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)
        self.assertEqual(report, report2)

    def test_02_human_approval_transition_guard_and_append_only_audit(self) -> None:
        req, c_rep, result, conflict = self._build_mixed_scenario()
        report = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)
        rec = report.escalation_records[0]

        # Reject AI / LLM / automated reviewer identities
        for bad_actor in ["llm", "AI", "agent", "gemini-pro", "gpt-4", "auto_reviewer", "   "]:
            with self.assertRaises(UnauthorizedReviewerError, msg=f"{bad_actor} must be blocked"):
                record_human_escalation_action(
                    rec, EscalationStatus.ACKNOWLEDGED, bad_actor, "Reviewed", FIXED_TS + timedelta(seconds=10)
                )

        # Reject empty note
        with self.assertRaises(EscalationError):
            record_human_escalation_action(
                rec, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "   ", FIXED_TS + timedelta(seconds=10)
            )

        # Reject naive timestamp
        with self.assertRaises(ValueError):
            record_human_escalation_action(
                rec, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "Reviewed", datetime(2025, 6, 29, 20, 1, 0)
            )

        # Reject backdated timestamp
        with self.assertRaises(EscalationError):
            record_human_escalation_action(
                rec, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "Backdated", FIXED_TS - timedelta(seconds=1)
            )

        # Valid transition sequence: PENDING -> ACKNOWLEDGED -> ESCALATED_EXTERNAL -> RESOLVED_MANUALLY
        rec1 = record_human_escalation_action(
            rec, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "Supervisor reviewing.", FIXED_TS + timedelta(seconds=30)
        )
        rec2 = record_human_escalation_action(
            rec1, EscalationStatus.ESCALATED_EXTERNAL, "DR-MEDCTRL-04", "Mutual aid notified.", FIXED_TS + timedelta(seconds=90)
        )
        rec3 = record_human_escalation_action(
            rec2, EscalationStatus.RESOLVED_MANUALLY, "DR-MEDCTRL-04", "Accepted by regional center.", FIXED_TS + timedelta(seconds=180)
        )
        self.assertEqual(rec3.escalation_status, EscalationStatus.RESOLVED_MANUALLY)
        self.assertEqual(len(rec3.audit_history), 4)
        self.assertEqual(rec.escalation_status, EscalationStatus.PENDING_HUMAN_REVIEW)  # original immutable!

        # Terminal state cannot transition further
        with self.assertRaises(InvalidEscalationTransitionError):
            record_human_escalation_action(
                rec3, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "Reopen?", FIXED_TS + timedelta(seconds=240)
            )
        # Self-transition illegal
        with self.assertRaises(InvalidEscalationTransitionError):
            record_human_escalation_action(
                rec1, EscalationStatus.ACKNOWLEDGED, "SUP-EMS-01", "Again?", FIXED_TS + timedelta(seconds=60)
            )

    def test_03_unknown_attribution_and_stale_timeout_statuses(self) -> None:
        req = OptimizationRequest.model_validate({
            "optimization_id": "OPT-ESC-STALE",
            "patients": [_pat("EMG-S1", "P1", "critical", ["H002"], {"H002": 5.0})],
            "hospitals": [_hosp("H002", resource_timestamp_utc="2025-06-29T18:00:00Z")],
            "request_timestamp_utc": "2025-06-29T20:00:00Z",
        })
        c_rep = build_resource_constraints(req)
        for status, expected_action_tag in [
            (OptimizationStatus.STALE_DATA_REJECTED, "DATA_REFRESH_REQUIRED"),
            (OptimizationStatus.SOLVER_TIMEOUT, "MANUAL_SOLVER_TIMEOUT_REVIEW"),
            (OptimizationStatus.NO_COMPATIBLE_ASSIGNMENTS, "NO_COMPATIBLE_FACILITY"),
        ]:
            result = OptimizationResult(
                optimization_id=req.optimization_id,
                optimization_status=status,
                solver_status=SolverStatus.UNKNOWN if status == OptimizationStatus.SOLVER_TIMEOUT else SolverStatus.NOT_RUN,
                objective_value=None,
                patient_assignments=[],
                unassigned_patients=[
                    UnassignedPatient(
                        patient_id="P1",
                        emergency_id="EMG-S1",
                        clinician_confirmed_severity="critical",
                        reasons=[status.value],
                    )
                ],
                hospital_resource_utilization=[],  # Incomplete -> UNKNOWN!
                constraint_validation_summary=ConstraintValidationSummary(
                    all_constraints_satisfied=False,
                    no_over_allocation=True,
                    only_compatible_assignments=True,
                    no_unavailable_hospital_assignments=True,
                    limited_capacity_restrictions_respected=True,
                    no_duplicate_patient_assignments=True,
                    violations=[status.value],
                ),
                generated_timestamp_utc=FIXED_TS,
            )
            conflict = analyze_resource_conflicts(req, c_rep, result)
            esc = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)
            rec = esc.escalation_records[0]
            self.assertEqual(rec.attribution_status, "UNKNOWN")
            self.assertTrue(any(expected_action_tag in a for a in rec.recommended_actions))
            self.assertTrue(any("VERIFY_INCOMPLETE_DATA" in a for a in rec.recommended_actions))
            self.assertEqual(rec.alternative_compatible_hospitals[0].shortfalls[0].resource_state, "UNKNOWN")

    def test_04_json_save_load_persistence_roundtrip_and_readonly_guard(self) -> None:
        req, c_rep, result, conflict = self._build_mixed_scenario()
        report = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)
        updated_first = record_human_escalation_action(
            report.escalation_records[0],
            EscalationStatus.ACKNOWLEDGED,
            "SUP-EMS-07",
            "On phone with medical control.",
            FIXED_TS + timedelta(seconds=45),
        )
        updated_report = report.model_copy(
            update={"escalation_records": [updated_first, *report.escalation_records[1:]]}
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "escalations" / "report.json"
            saved = save_escalation_report(updated_report, out_path)
            reloaded = load_escalation_report(saved)
            self.assertEqual(reloaded, updated_report)
            self.assertEqual(len(reloaded.escalation_records[0].audit_history), 2)

            # Corrupt JSON rejected by Pydantic validation
            bad_path = Path(tmp) / "corrupt.json"
            bad_path.write_text('{"bad": true}', encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_escalation_report(bad_path)

            # Refuse writing inside mediflow_output/
            with self.assertRaises(ValueError):
                save_escalation_report(
                    updated_report,
                    PROJECT_ROOT / "mediflow_output" / "escalation_should_fail.json",
                )

    def test_05_zero_unassigned_patients(self) -> None:
        req = OptimizationRequest.model_validate({
            "optimization_id": "OPT-ESC-ZERO",
            "patients": [_pat("EMG-OK", "P1", "high", ["H002"], {"H002": 3.0})],
            "hospitals": [_hosp("H002")],
            "request_timestamp_utc": "2025-06-29T20:00:00Z",
        })
        c_rep = build_resource_constraints(req)
        result = OptimizationResult(
            optimization_id=req.optimization_id,
            optimization_status=OptimizationStatus.OPTIMAL,
            solver_status=SolverStatus.OPTIMAL,
            objective_value=3.0,
            patient_assignments=[
                PatientAssignment(
                    patient_id="P1",
                    emergency_id="EMG-OK",
                    assigned_hospital_id="H002",
                    operating_status="Operational",
                    required_bed_type="icu",
                    uses_icu=True,
                    uses_ventilator=True,
                    distance_km=3.0,
                    travel_cost=3.0,
                )
            ],
            unassigned_patients=[],
            hospital_resource_utilization=[_util("H002", "Operational", 1, icu=(2, 1), vent=(1, 1))],
            constraint_validation_summary=ConstraintValidationSummary(
                all_constraints_satisfied=True,
                no_over_allocation=True,
                only_compatible_assignments=True,
                no_unavailable_hospital_assignments=True,
                limited_capacity_restrictions_respected=True,
                no_duplicate_patient_assignments=True,
            ),
            generated_timestamp_utc=FIXED_TS,
        )
        conflict = analyze_resource_conflicts(req, c_rep, result)
        esc = build_escalation_report(req, c_rep, result, conflict, generated_at_utc=FIXED_TS)
        self.assertFalse(esc.escalation_required)
        self.assertEqual(esc.total_unassigned, 0)
        self.assertEqual(esc.escalation_records, [])
        self.assertTrue(esc.requires_human_approval)
        self.assertFalse(esc.automatic_dispatch_performed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
