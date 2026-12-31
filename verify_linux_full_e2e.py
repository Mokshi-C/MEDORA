"""Complete zero-mock Linux / Docker / Colab verification script for MediFlow AI.

Runs:
1. Full Phase 5 OR-Tools CP-SAT unit & integration suite (resource_optimization_engine/tests).
2. Full Phase 6 LangGraph + OR-Tools suite (including test_09_real_langgraph_and_ortools_multi_patient).
3. Live HTTP round-trip against a running FastAPI bridge at BASE_URL:
   - Health check (verifies ortools_available=True & langgraph_available=True)
   - Live XGBoost inference across all 50 hospitals
   - Single emergency optimization + LangGraph interrupt -> APPROVED -> Resume -> Final recommendation
   - Multiple simultaneous emergencies + shared resource contention
   - Rejection path -> Resume -> REJECTED_BY_HUMAN_REVIEWER
   - Unavailable hospital closure -> Dynamic replanning re-optimization

Usage (inside Docker container or Google Colab):
    python verify_linux_full_e2e.py
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = "http://127.0.0.1:8000/api/v1"


def post(path: str, payload: dict, timeout: int = 60) -> tuple[int, dict]:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def get(path: str) -> tuple[int, dict]:
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main() -> int:
    print("=== STEP 1: PHASE 5 FULL OR-TOOLS CP-SAT TEST SUITE ===")
    p5 = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "resource_optimization_engine/tests", "-v"],
        check=False,
    )
    print(f"Phase 5 exit code: {p5.returncode}")

    print("\n=== STEP 2: PHASE 6 FULL LANGGRAPH + OR-TOOLS TEST SUITE ===")
    p6 = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "mediflow_orchestrator/tests", "-v"],
        check=False,
    )
    print(f"Phase 6 exit code: {p6.returncode}")

    print("\n=== STEP 3: LIVE FASTAPI + OR-TOOLS + LANGGRAPH HTTP ROUND-TRIP ===")
    code, health = get("/health")
    print(f"GET /health -> HTTP {code}: {health.get('data')}")
    assert code == 200
    assert health["data"]["ortools_available"] is True, "Expected ortools_available=True on Linux!"
    assert health["data"]["langgraph_available"] is True, "Expected langgraph_available=True on Linux!"

    code, hi = post("/ai/hospital-intelligence?live_inference=true", {
        "as_of_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_resource_staleness_minutes": 0,
    }, timeout=90)
    assert code == 200 and len(hi["data"]["report"]["hospitals"]) == 50
    report = hi["data"]["report"]
    print(f"POST /ai/hospital-intelligence?live_inference=true -> HTTP {code}, 50 hospitals OK")

    emg1 = {
        "patient_id": "LINUX-P1",
        "emergency_id": f"LINUX-E1-{int(time.time())}",
        "latitude": 13.0827,
        "longitude": 80.2707,
        "emergency_category": "cardiac",
        "clinician_confirmed_severity": "critical",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-LINUX-01",
        "required_specialty": "cardiology",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    emg2 = {
        "patient_id": "LINUX-P2",
        "emergency_id": f"LINUX-E2-{int(time.time())}",
        "latitude": 13.0900,
        "longitude": 80.2600,
        "emergency_category": "trauma",
        "clinician_confirmed_severity": "high",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-LINUX-02",
        "required_specialty": "trauma_care",
        "requires_icu": True,
        "requires_ventilator": True,
        "required_bed_type": "icu",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }
    emg3 = {
        "patient_id": "LINUX-P3",
        "emergency_id": f"LINUX-E3-{int(time.time())}",
        "latitude": 26.8467,
        "longitude": 80.9462,
        "emergency_category": "neurological",
        "clinician_confirmed_severity": "moderate",
        "severity_source": "clinician_confirmed",
        "confirmed_by_clinician_id": "DR-LINUX-03",
        "required_specialty": "neurology",
        "requires_icu": False,
        "requires_ventilator": False,
        "required_bed_type": "emergency",
        "request_timestamp_utc": "2025-06-29T20:00:00Z",
    }

    # Single emergency allocation
    c_one, b_one = post("/ai/optimization/batch", {
        "optimization_id": f"OPT-SINGLE-{int(time.time())}",
        "requests": [emg1],
        "as_of_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_report_age_minutes": 0,
        "max_resource_staleness_minutes": 0,
    })
    br_one = b_one["data"]["report"]
    opt_one = br_one.get("optimization_result") or {}
    print(f"SINGLE BATCH -> HTTP {c_one}, status={br_one['pipeline_status']}, opt_status={opt_one.get('optimization_status')}, solver={opt_one.get('solver_status')}, assigned={len(opt_one.get('patient_assignments') or [])}")

    # 3-emergency multi-requirement batch optimization
    c_b, b = post("/ai/optimization/batch", {
        "optimization_id": f"OPT-LINUX-{int(time.time())}",
        "requests": [emg1, emg2, emg3],
        "as_of_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_report_age_minutes": 0,
        "max_resource_staleness_minutes": 0,
    })
    br = b["data"]["report"]
    opt_res = br.get("optimization_result") or {}
    cvs = opt_res.get("constraint_validation_summary") or {}
    print(
        f"3-EMERGENCY BATCH -> HTTP {c_b}, status={br['pipeline_status']}, "
        f"opt_status={opt_res.get('optimization_status')}, solver={opt_res.get('solver_status')}, "
        f"assigned={len(opt_res.get('patient_assignments') or [])}, "
        f"unassigned={len(opt_res.get('unassigned_patients') or [])}, "
        f"all_constraints_satisfied={cvs.get('all_constraints_satisfied')}, "
        f"no_over_allocation={cvs.get('no_over_allocation')}"
    )
    assert cvs.get("all_constraints_satisfied") is True
    assert cvs.get("no_over_allocation") is True
    assert cvs.get("only_compatible_assignments") is True
    assert cvs.get("no_unavailable_hospital_assignments") is True

    # APPROVED round-trip (3 simultaneous emergencies)
    wf_app = f"WF-LINUX-APP-{int(time.time())}"
    c_s, rs = post("/ai/workflows/start", {
        "workflow_id": wf_app,
        "optimization_id": f"OPT-{wf_app}",
        "raw_requests": [emg1, emg2, emg3],
        "as_of_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_report_age_minutes": 0,
        "max_resource_staleness_minutes": 0,
        "max_approval_pause_minutes": 10,
    })
    assignable = rs["data"]["human_approval_payload"]["assignable_emergency_ids"]
    print(f"START(APP) -> HTTP {c_s}, status={rs['status']}, assignable={assignable}")
    assert rs["status"] == "INTERRUPTED" and len(assignable) >= 1
    time.sleep(0.3)
    c_a, ra = post(f"/ai/workflows/{wf_app}/approve", {
        "workflow_id": wf_app,
        "decision": {
            "reviewer_id": "DR-SUP-LINUX",
            "decision": "APPROVED",
            "approved_emergency_ids": assignable,
            "reviewer_note": "Approved real CP-SAT assignments in Linux container.",
            "decided_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
    })
    print(f"APPROVE -> HTTP {c_a}, envelope={ra['status']}, final={ra['data']['pipeline_status']}")
    assert c_a == 200 and ra["data"]["pipeline_status"] == "APPROVED_FOR_MANUAL_DISPATCH"

    # REJECTED round-trip
    wf_rej = f"WF-LINUX-REJ-{int(time.time())}"
    post("/ai/workflows/start", {
        "workflow_id": wf_rej,
        "optimization_id": f"OPT-{wf_rej}",
        "raw_requests": [emg1],
        "as_of_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_report_age_minutes": 0,
        "max_resource_staleness_minutes": 0,
        "max_approval_pause_minutes": 10,
    })
    time.sleep(0.3)
    c_r, rr = post(f"/ai/workflows/{wf_rej}/approve", {
        "workflow_id": wf_rej,
        "decision": {
            "reviewer_id": "DR-SUP-LINUX",
            "decision": "REJECTED",
            "approved_emergency_ids": [],
            "reviewer_note": "Rejected assignment for manual review.",
            "decided_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
    })
    print(f"REJECT -> HTTP {c_r}, envelope={rr['status']}, final={rr['data']['pipeline_status']}")
    assert c_r == 200 and rr["data"]["pipeline_status"] == "REJECTED_BY_HUMAN_REVIEWER"

    # Dynamic replanning with hospital closure
    first_hid = rs["data"]["human_approval_payload"]["proposed_assignments"][0]["assigned_hospital_id"]
    updated = copy.deepcopy(report)
    for h_rec in updated["hospitals"]:
        if h_rec["profile"]["hospital_id"] == first_hid:
            h_rec["dispatch_assessment"]["operating_status"] = "Completely Unavailable"
            h_rec["dispatch_assessment"]["dispatch_eligible"] = False
            h_rec["dispatch_assessment"]["dispatch_status"] = "EXCLUDED_UNAVAILABLE"
            h_rec["dispatch_assessment"]["dispatch_capacity_factor"] = 0.0
            h_rec["dispatch_assessment"]["exclusion_reasons"] = ["SIMULATED_CLOSURE_EVENT"]
            for k in (
                "available_general_beds", "available_icu_beds", "available_emergency_beds",
                "available_ventilators", "cardiologists_on_duty", "neurologists_on_duty",
                "orthopaedic_specialists_on_duty", "trauma_specialists_on_duty",
                "emergency_doctors_on_duty", "nurses_on_duty", "emergency_teams_available",
            ):
                h_rec["observed_dispatchable_resources"][k] = 0
    op, lim, unavail, elig, restr, excl = [], [], [], [], [], []
    for h_rec in updated["hospitals"]:
        hid = h_rec["profile"]["hospital_id"]
        st = h_rec["dispatch_assessment"]["operating_status"]
        if st == "Operational": op.append(hid)
        elif st == "Temporarily Limited": lim.append(hid)
        else: unavail.append(hid)
        if h_rec["dispatch_assessment"]["dispatch_eligible"]:
            elig.append(hid)
            if h_rec["dispatch_assessment"]["dispatch_capacity_factor"] < 1: restr.append(hid)
        else:
            excl.append(hid)
    updated["summary"].update({
        "total_hospitals": len(updated["hospitals"]),
        "operational_count": len(op),
        "temporarily_limited_count": len(lim),
        "completely_unavailable_count": len(unavail),
        "eligible_count": len(elig),
        "eligible_restricted_count": len(restr),
        "excluded_count": len(excl),
        "eligible_hospital_ids": elig,
        "restricted_eligible_hospital_ids": restr,
        "excluded_hospital_ids": excl,
        "unavailable_hospital_ids": unavail,
    })
    c_rp, rrp = post("/ai/replanning/evaluate", {
        "previous_optimization_id": f"OPT-{wf_app}",
        "replan_version": 2,
        "max_replanning_cycles": 5,
        "previous_report": report,
        "updated_report": updated,
        "previous_requests": [emg1, emg2],
        "current_requests": [emg1, emg2],
        "reference_timestamp_utc": "2025-06-29T20:00:00Z",
        "max_report_age_minutes": 0,
        "max_resource_staleness_minutes": 0,
    })
    print(f"REPLAN (closed {first_hid}) -> HTTP {c_rp}, status={rrp['data']['result']['status']}")
    assert c_rp == 200
    return 0 if (p5.returncode == 0 and p6.returncode == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
