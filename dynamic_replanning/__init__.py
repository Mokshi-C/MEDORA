"""MediFlow AI — Phase 7 Intelligent Dynamic Replanning."""
from .change_detector import EventDeduplicator, compute_batch_idempotency_key, detect_changes
from .graph_integration import make_replanning_node, should_trigger_replanning
from .reassessment import assess_replanning_need
from .reoptimizer import (
    SolverFn,
    compare_recommendations,
    load_replanning_result,
    run_dynamic_replanning,
    save_replanning_result,
)
from .schemas import (
    AssignmentChange,
    AssignmentChangeType,
    EscalationPriorityChange,
    HospitalSnapshotDiff,
    ReassessmentReport,
    RecommendationChangeReport,
    ReplanningEvent,
    ReplanningEventType,
    ReplanningResult,
    ReplanningStatus,
    ReplanningVersionInfo,
    ResourceDelta,
    SCHEMA_VERSION,
    StatusChange,
)

__all__ = [
    "AssignmentChange",
    "AssignmentChangeType",
    "EscalationPriorityChange",
    "EventDeduplicator",
    "HospitalSnapshotDiff",
    "ReassessmentReport",
    "RecommendationChangeReport",
    "ReplanningEvent",
    "ReplanningEventType",
    "ReplanningResult",
    "ReplanningStatus",
    "ReplanningVersionInfo",
    "ResourceDelta",
    "SCHEMA_VERSION",
    "SolverFn",
    "StatusChange",
    "assess_replanning_need",
    "compare_recommendations",
    "compute_batch_idempotency_key",
    "detect_changes",
    "load_replanning_result",
    "make_replanning_node",
    "run_dynamic_replanning",
    "save_replanning_result",
    "should_trigger_replanning",
]
