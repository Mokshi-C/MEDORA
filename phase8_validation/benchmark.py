"""Phase 8 Sections 3 & 6: Real Performance, Scalability & Solver Benchmark Harness.

Measures ACTUAL wall-clock runtime and peak Python memory (``tracemalloc``) across
all MediFlow AI stages and scaling workloads (1, 5, 10, 15, 25, 50 emergencies).

Zero fabricated numbers:
- On hosts where OR-Tools DLLs are blocked (Windows Application Control), solver
  benchmarks record ``status='SKIPPED_ORTOOLS_UNAVAILABLE'`` with ``elapsed_ms=None``.
- Run inside Google Colab/Linux for real OR-Tools CP-SAT timings and solver statuses.
- Never modifies optimization objectives or relaxes constraints for speed.
"""
from __future__ import annotations

import copy
import json
import sys
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hospital_intelligence_agent.agent import HospitalIntelligenceAgent
from hospital_intelligence_agent.schemas import HospitalIntelligenceReport
from intelligent_dispatch_agent.schemas import PatientDispatchRequest
from resource_optimization_engine.batch_builder import build_optimization_request_from_phase4
from resource_optimization_engine.conflict_handler import analyze_resource_conflicts
from resource_optimization_engine.escalation import build_escalation_report
from resource_optimization_engine.resource_constraints import build_resource_constraints
from dynamic_replanning.reoptimizer import run_dynamic_replanning

REPORT_JSON_PATH = PROJECT_ROOT / "hospital_intelligence_output" / "hospital_intelligence_report.json"
T0 = datetime(2025, 6, 29, 20, 0, 0, tzinfo=timezone.utc)
WORKLOAD_SIZES = (1, 5, 10, 15, 25, 50)


def _probe_ortools() -> tuple[Optional[Callable[..., Any]], Optional[str]]:
    try:
        from resource_optimization_engine.solver import solve_optimization

        return solve_optimization, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _build_diverse_requests(count: int) -> List[PatientDispatchRequest]:
    templates = [
        ("cardiac", "critical", "cardiology", True, True, "icu"),
        ("trauma", "high", "trauma_care", False, False, "emergency"),
        ("neurological", "high", "neurology", True, False, "icu"),
        ("orthopaedic", "moderate", "orthopaedics", False, False, "general"),
        ("general_emergency", "low", "emergency_care", False, False, "general"),
    ]
    reqs: List[PatientDispatchRequest] = []
    for i in range(count):
        cat, sev, spec, icu, vent, bed = templates[i % len(templates)]
        reqs.append(
            PatientDispatchRequest.model_validate(
                {
                    "patient_id": f"P{i + 1:03d}",
                    "emergency_id": f"EMG-B-{i + 1:03d}",
                    "latitude": 12.95 + (i % 10) * 0.02,
                    "longitude": 80.15 + ((i // 10) % 10) * 0.02,
                    "emergency_category": cat,
                    "clinician_confirmed_severity": sev,
                    "severity_source": "clinician_confirmed",
                    "confirmed_by_clinician_id": "DR-BENCH-01",
                    "required_specialty": spec,
                    "requires_icu": icu,
                    "requires_ventilator": vent,
                    "required_bed_type": bed,
                    "request_timestamp_utc": "2025-06-29T20:00:00Z",
                }
            )
        )
    return reqs


def run_phase8_benchmarks(
    workload_sizes: tuple[int, ...] = WORKLOAD_SIZES,
    include_live_phase3: bool = True,
    max_solve_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Run real timing and peak-memory measurements across Phases 3-7."""
    solve_fn, ort_err = _probe_ortools()
    raw_report = json.loads(REPORT_JSON_PATH.read_text(encoding="utf-8"))
    base_report = HospitalIntelligenceReport.model_validate(raw_report)

    results: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "ortools_available": solve_fn is not None,
        "ortools_unavailable_reason": ort_err,
        "hospital_count": len(base_report.hospitals),
        "phase3_hospital_intelligence": None,
        "workloads": [],
        "synthetic_only": True,
    }

    if include_live_phase3:
        tracemalloc.start()
        t0 = time.perf_counter()
        agent = HospitalIntelligenceAgent()
        t_init = time.perf_counter()
        _ = agent.generate_snapshot(as_of_timestamp_utc=T0)
        t_end = time.perf_counter()
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        results["phase3_hospital_intelligence"] = {
            "init_load_ms": round((t_init - t0) * 1000.0, 2),
            "snapshot_inference_ms": round((t_end - t_init) * 1000.0, 2),
            "total_ms": round((t_end - t0) * 1000.0, 2),
            "peak_python_memory_mb": round(peak_bytes / (1024 * 1024), 2),
        }

    for n in workload_sizes:
        reqs = _build_diverse_requests(n)
        tracemalloc.start()

        t_d0 = time.perf_counter()
        opt_req = build_optimization_request_from_phase4(
            optimization_id=f"OPT-BENCH-{n}",
            requests=reqs,
            hospital_snapshot_or_report=base_report,
            request_timestamp_utc=T0,
            max_optimization_time_seconds=max_solve_seconds,
        )
        t_d1 = time.perf_counter()
        c_rep = build_resource_constraints(opt_req)
        t_c1 = time.perf_counter()

        entry: Dict[str, Any] = {
            "emergency_count": n,
            "dispatch_batch_build_ms": round((t_d1 - t_d0) * 1000.0, 2),
            "constraint_build_ms": round((t_c1 - t_d1) * 1000.0, 2),
            "shared_constraint_count": len(c_rep.shared_resource_constraints),
            "solver_status": "SKIPPED_ORTOOLS_UNAVAILABLE",
            "optimization_status": "SKIPPED_ORTOOLS_UNAVAILABLE",
            "solver_ms": None,
            "conflict_analysis_ms": None,
            "escalation_ms": None,
            "replanning_ms": None,
            "assigned_count": None,
            "unassigned_count": None,
            "no_over_allocation": None,
            "no_duplicate_assignments": None,
        }

        if solve_fn is not None:
            t_s0 = time.perf_counter()
            opt_res = solve_fn(opt_req, constraint_report=c_rep)
            t_s1 = time.perf_counter()
            conflict = analyze_resource_conflicts(opt_req, c_rep, opt_res)
            t_cf1 = time.perf_counter()
            _ = build_escalation_report(opt_req, c_rep, opt_res, conflict, generated_at_utc=T0)
            t_es1 = time.perf_counter()

            # Dynamic replanning benchmark: close first assigned hospital if any
            if opt_res.patient_assignments:
                closed_hid = opt_res.patient_assignments[0].assigned_hospital_id
                upd_raw = copy.deepcopy(raw_report)
                for h in upd_raw["hospitals"]:
                    if h["profile"]["hospital_id"] == closed_hid:
                        h["dispatch_assessment"]["operating_status"] = "Completely Unavailable"
                        h["dispatch_assessment"]["dispatch_eligible"] = False
                        h["dispatch_assessment"]["dispatch_status"] = "EXCLUDED_UNAVAILABLE"
                        h["dispatch_assessment"]["dispatch_capacity_factor"] = 0.0
                        h["dispatch_assessment"]["exclusion_reasons"] = ["BENCHMARK_CLOSURE"]
                        for k in (
                            "available_general_beds", "available_icu_beds", "available_emergency_beds",
                            "available_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
                            "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
                            "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
                        ):
                            h["observed_dispatchable_resources"][k] = 0
                upd_report = HospitalIntelligenceReport.model_validate(upd_raw)
                t_rp0 = time.perf_counter()
                _ = run_dynamic_replanning(
                    base_report, upd_report, reqs, reqs, opt_res, conflict,
                    solver_fn=solve_fn, generated_at_utc=T0,
                )
                t_rp1 = time.perf_counter()
                entry["replanning_ms"] = round((t_rp1 - t_rp0) * 1000.0, 2)

            assigned_eids = [a.emergency_id for a in opt_res.patient_assignments]
            entry.update(
                {
                    "solver_status": opt_res.solver_status.value,
                    "optimization_status": opt_res.optimization_status.value,
                    "solver_ms": round((t_s1 - t_s0) * 1000.0, 2),
                    "conflict_analysis_ms": round((t_cf1 - t_s1) * 1000.0, 2),
                    "escalation_ms": round((t_es1 - t_cf1) * 1000.0, 2),
                    "assigned_count": len(opt_res.patient_assignments),
                    "unassigned_count": len(opt_res.unassigned_patients),
                    "no_over_allocation": opt_res.constraint_validation_summary.no_over_allocation,
                    "no_duplicate_assignments": (len(assigned_eids) == len(set(assigned_eids))),
                    "all_constraints_satisfied": opt_res.constraint_validation_summary.all_constraints_satisfied,
                }
            )

        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        entry["peak_python_memory_mb"] = round(peak_bytes / (1024 * 1024), 2)
        results["workloads"].append(entry)

    return results


if __name__ == "__main__":
    out_path = PROJECT_ROOT / "phase8_output" / "phase8_benchmark_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bench = run_phase8_benchmarks()
    out_path.write_text(json.dumps(bench, indent=2), encoding="utf-8")
    print(f"Benchmark report written to: {out_path}")
    print(json.dumps(bench, indent=2))
