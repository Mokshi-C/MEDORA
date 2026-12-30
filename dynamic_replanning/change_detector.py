"""Phase 7 Step 7.1: Deterministic Change Detection & Event Deduplication.

Detects all 8 operational change triggers between two validated Phase 3
``HospitalIntelligenceReport`` snapshots and emergency request sets without
any WebSocket or database infrastructure.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from hospital_intelligence_agent.schemas import (
    HospitalIntelligenceRecord,
    HospitalIntelligenceReport,
)
from resource_optimization_engine.conflict_handler import ResourceConflictReport

from .schemas import (
    HospitalSnapshotDiff,
    ReplanningEvent,
    ReplanningEventType,
    ResourceDelta,
    StatusChange,
)

# Exact field mapping from ObservedDispatchableResources -> canonical resource name
_TRACKED_OBSERVED_FIELDS: Tuple[Tuple[str, str, ReplanningEventType], ...] = (
    ("available_general_beds", "general_beds", ReplanningEventType.GENERAL_BEDS_CHANGED),
    ("available_icu_beds", "icu_beds", ReplanningEventType.ICU_CAPACITY_CHANGED),
    ("available_emergency_beds", "emergency_beds", ReplanningEventType.GENERAL_BEDS_CHANGED),
    ("available_ventilators", "ventilators", ReplanningEventType.VENTILATOR_AVAILABILITY_CHANGED),
    ("cardiologists_on_duty", "cardiologists_on_duty", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("neurologists_on_duty", "neurologists_on_duty", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("orthopaedic_specialists_on_duty", "orthopaedic_specialists_on_duty", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("trauma_specialists_on_duty", "trauma_specialists_on_duty", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("emergency_doctors_on_duty", "doctors", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("nurses_on_duty", "nurses", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
    ("emergency_teams_available", "emergency_teams", ReplanningEventType.SPECIALIST_AVAILABILITY_CHANGED),
)


class EventDeduplicator:
    """In-memory event ID + content fingerprint guard preventing duplicate replans."""

    def __init__(self) -> None:
        self._seen_event_ids: Set[str] = set()
        self._seen_fingerprints: Set[str] = set()

    def filter_new(
        self,
        events: Sequence[ReplanningEvent],
    ) -> Tuple[List[ReplanningEvent], List[str]]:
        fresh: List[ReplanningEvent] = []
        dups: List[str] = []
        for ev in events:
            fp = ev.fingerprint()
            if ev.event_id in self._seen_event_ids or fp in self._seen_fingerprints:
                dups.append(ev.event_id)
                continue
            self._seen_event_ids.add(ev.event_id)
            self._seen_fingerprints.add(fp)
            fresh.append(ev)
        return fresh, dups

    def seen_event_ids(self) -> Set[str]:
        return set(self._seen_event_ids)


def compute_batch_idempotency_key(
    events: Sequence[ReplanningEvent],
    previous_as_of_utc: datetime,
    updated_as_of_utc: datetime,
    current_emergency_ids: Iterable[str],
) -> str:
    """Produce a stable idempotency key for a replanning evaluation."""
    payload = {
        "prev_ts": previous_as_of_utc.astimezone(timezone.utc).isoformat(),
        "upd_ts": updated_as_of_utc.astimezone(timezone.utc).isoformat(),
        "emergencies": sorted(current_emergency_ids),
        "events": sorted(e.fingerprint() for e in events),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]


def _make_event_id(prefix: str, key: str, ts: datetime) -> str:
    digest = hashlib.sha256(f"{prefix}|{key}|{ts.isoformat()}".encode("utf-8")).hexdigest()[:10]
    return f"EV-{prefix}-{digest}"


def _read_obs(rec: HospitalIntelligenceRecord, attr: str) -> int:
    val = getattr(rec.observed_dispatchable_resources, attr, None)
    return 0 if val is None else int(val)


def detect_changes(
    previous_report: HospitalIntelligenceReport,
    updated_report: HospitalIntelligenceReport,
    previous_emergency_ids: Sequence[str],
    current_emergency_ids: Sequence[str],
    conflict_report: Optional[ResourceConflictReport] = None,
    reference_timestamp_utc: Optional[datetime] = None,
    max_report_age_minutes: int = 0,
) -> Tuple[List[ReplanningEvent], HospitalSnapshotDiff]:
    """Deterministically detect all 8 change types between previous and updated state."""
    prev_map: Dict[str, HospitalIntelligenceRecord] = {
        h.profile.hospital_id: h for h in previous_report.hospitals
    }
    upd_map: Dict[str, HospitalIntelligenceRecord] = {
        h.profile.hospital_id: h for h in updated_report.hospitals
    }
    prev_as_of = previous_report.as_of_timestamp_utc.astimezone(timezone.utc)
    upd_as_of = updated_report.as_of_timestamp_utc.astimezone(timezone.utc)

    events: List[ReplanningEvent] = []
    event_types_set: Set[ReplanningEventType] = set()
    status_changes: List[StatusChange] = []
    deltas: List[ResourceDelta] = []
    newly_unavail: List[str] = []
    newly_avail: List[str] = []
    elig_changed: List[str] = []
    has_reduction = False
    has_increase = False

    for hid in sorted(set(prev_map.keys()) | set(upd_map.keys())):
        p_rec = prev_map.get(hid)
        u_rec = upd_map.get(hid)
        if p_rec is None or u_rec is None:
            elig_changed.append(hid)
            event_types_set.add(ReplanningEventType.OPERATIONAL_STATUS_CHANGED)
            continue

        p_st = p_rec.dispatch_assessment.operating_status
        u_st = u_rec.dispatch_assessment.operating_status
        if p_st != u_st:
            status_changes.append(StatusChange(hospital_id=hid, previous_status=p_st, updated_status=u_st))
            event_types_set.add(ReplanningEventType.OPERATIONAL_STATUS_CHANGED)
            if u_st == "Completely Unavailable":
                newly_unavail.append(hid)
            elif p_st == "Completely Unavailable":
                newly_avail.append(hid)
            events.append(
                ReplanningEvent(
                    event_id=_make_event_id("STATUS", f"{hid}:{p_st}->{u_st}", upd_as_of),
                    event_type=ReplanningEventType.OPERATIONAL_STATUS_CHANGED,
                    occurred_at_utc=upd_as_of,
                    hospital_id=hid,
                    details={"previous_status": p_st, "updated_status": u_st},
                )
            )

        if p_rec.dispatch_assessment.dispatch_eligible != u_rec.dispatch_assessment.dispatch_eligible:
            elig_changed.append(hid)

        for obs_attr, res_name, ev_type in _TRACKED_OBSERVED_FIELDS:
            prev_qty = _read_obs(p_rec, obs_attr)
            upd_qty = _read_obs(u_rec, obs_attr)
            diff_qty = upd_qty - prev_qty
            if diff_qty == 0:
                continue
            direction = "INCREASED" if diff_qty > 0 else "DECREASED"
            if diff_qty < 0:
                has_reduction = True
            else:
                has_increase = True
            deltas.append(
                ResourceDelta(
                    hospital_id=hid,
                    resource_name=res_name,
                    previous_available=prev_qty,
                    updated_available=upd_qty,
                    delta=diff_qty,
                    direction=direction,
                )
            )
            event_types_set.add(ev_type)
            events.append(
                ReplanningEvent(
                    event_id=_make_event_id(res_name.upper(), f"{hid}:{prev_qty}->{upd_qty}", upd_as_of),
                    event_type=ev_type,
                    occurred_at_utc=upd_as_of,
                    hospital_id=hid,
                    details={
                        "resource_name": res_name,
                        "previous_available": prev_qty,
                        "updated_available": upd_qty,
                        "delta": diff_qty,
                    },
                )
            )

    # New emergency requests
    prev_eids = set(previous_emergency_ids)
    new_eids = sorted(eid for eid in current_emergency_ids if eid not in prev_eids)
    for eid in new_eids:
        event_types_set.add(ReplanningEventType.NEW_EMERGENCY_REGISTERED)
        events.append(
            ReplanningEvent(
                event_id=_make_event_id("NEW_EMG", eid, upd_as_of),
                event_type=ReplanningEventType.NEW_EMERGENCY_REGISTERED,
                occurred_at_utc=upd_as_of,
                emergency_id=eid,
                details={"emergency_id": eid},
            )
        )

    # Staleness detection
    stale_detected = False
    if reference_timestamp_utc is not None:
        ref_utc = reference_timestamp_utc.astimezone(timezone.utc)
        age_min = (ref_utc - upd_as_of).total_seconds() / 60.0
        if age_min < 0 or age_min > float(max_report_age_minutes):
            stale_detected = True
            event_types_set.add(ReplanningEventType.STALE_HOSPITAL_DATA)
            events.append(
                ReplanningEvent(
                    event_id=_make_event_id("STALE", f"{age_min:.2f}", ref_utc),
                    event_type=ReplanningEventType.STALE_HOSPITAL_DATA,
                    occurred_at_utc=ref_utc,
                    details={"age_minutes": round(age_min, 4), "max_allowed": max_report_age_minutes},
                )
            )

    # Resource conflict detection
    conflict_detected = False
    if conflict_report is not None and conflict_report.contested_resources:
        conflict_detected = True
        event_types_set.add(ReplanningEventType.RESOURCE_CONFLICT_DETECTED)
        events.append(
            ReplanningEvent(
                event_id=_make_event_id("CONFLICT", f"{len(conflict_report.contested_resources)}", upd_as_of),
                event_type=ReplanningEventType.RESOURCE_CONFLICT_DETECTED,
                occurred_at_utc=upd_as_of,
                details={
                    "contested_count": len(conflict_report.contested_resources),
                    "unassigned_count": conflict_report.escalation_summary.unassigned_count,
                },
            )
        )

    diff = HospitalSnapshotDiff(
        previous_as_of_utc=prev_as_of,
        updated_as_of_utc=upd_as_of,
        newly_unavailable_hospitals=sorted(set(newly_unavail)),
        newly_available_hospitals=sorted(set(newly_avail)),
        eligibility_changed_hospitals=sorted(set(elig_changed)),
        status_changes=status_changes,
        resource_deltas=deltas,
        has_capacity_reduction=has_reduction,
        has_capacity_increase=has_increase,
        newly_registered_emergency_ids=new_eids,
        stale_data_detected=stale_detected,
        resource_conflict_detected=conflict_detected,
        detected_event_types=sorted(event_types_set, key=lambda e: e.value),
    )
    return events, diff
