"""add_ai_engine_persistence_tables

Revision ID: 9d4f7c2b1e08
Revises: 8c2d9a41e7f0
Create Date: 2026-12-29 20:42:00.000000

Purely additive migration creating:
  - ai_executions
  - ai_hospital_forecasts
  - replanning_events

Does NOT modify or drop any of Member 2's existing 10 tables.
DO NOT RUN against Supabase without explicit approval.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "9d4f7c2b1e08"
down_revision: Union[str, Sequence[str], None] = "8c2d9a41e7f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create ai_executions, ai_hospital_forecasts, and replanning_events tables."""
    op.create_table(
        "ai_executions",
        sa.Column("execution_id", sa.String(length=128), nullable=False),
        sa.Column("workflow_id", sa.String(length=128), nullable=False),
        sa.Column("optimization_id", sa.String(length=128), nullable=True),
        sa.Column("previous_execution_id", sa.String(length=128), nullable=True),
        sa.Column("emergency_code", sa.String(length=128), nullable=False),
        sa.Column("emergency_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("approval_status", sa.String(length=32), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("demand_model_version", sa.String(length=64), nullable=True),
        sa.Column("recommended_hospital_code", sa.String(length=64), nullable=True),
        sa.Column("assigned_hospital_code", sa.String(length=64), nullable=True),
        sa.Column("solver_status", sa.String(length=64), nullable=True),
        sa.Column("excluded_hospital_codes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("agent_statuses", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("agents_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("transitions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("timeline", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("decision_history", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("requires_human_approval", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("automatic_dispatch_performed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_synthetic_data", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_duration_ms", sa.Float(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "approval_status IN ('pending', 'approved', 'rejected', 'escalated_external', 'cancelled')",
            name=op.f("ck_ai_executions_approval_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["emergency_id"],
            ["emergencies.id"],
            name=op.f("fk_ai_executions_emergency_id_emergencies"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_executions")),
        sa.UniqueConstraint("execution_id", name=op.f("uq_ai_executions_execution_id")),
        sa.UniqueConstraint("workflow_id", name=op.f("uq_ai_executions_workflow_id")),
    )
    op.create_index(op.f("ix_ai_executions_approval_status"), "ai_executions", ["approval_status"], unique=False)
    op.create_index("ix_ai_executions_approval_status_created", "ai_executions", ["approval_status", "created_at"], unique=False)
    op.create_index(op.f("ix_ai_executions_emergency_code"), "ai_executions", ["emergency_code"], unique=False)
    op.create_index("ix_ai_executions_emergency_code_created", "ai_executions", ["emergency_code", "created_at"], unique=False)
    op.create_index(op.f("ix_ai_executions_emergency_id"), "ai_executions", ["emergency_id"], unique=False)
    op.create_index(op.f("ix_ai_executions_execution_id"), "ai_executions", ["execution_id"], unique=False)
    op.create_index(op.f("ix_ai_executions_optimization_id"), "ai_executions", ["optimization_id"], unique=False)
    op.create_index(op.f("ix_ai_executions_previous_execution_id"), "ai_executions", ["previous_execution_id"], unique=False)
    op.create_index(op.f("ix_ai_executions_status"), "ai_executions", ["status"], unique=False)
    op.create_index(op.f("ix_ai_executions_workflow_id"), "ai_executions", ["workflow_id"], unique=False)

    op.create_table(
        "ai_hospital_forecasts",
        sa.Column("hospital_id", sa.UUID(), nullable=True),
        sa.Column("hospital_code", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=64), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("forecast_horizon_hours", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("as_of_timestamp_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_start_timestamp_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("target_end_timestamp_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("predicted_at_utc", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("feature_hash", sa.String(length=64), nullable=False),
        sa.Column("prediction_raw", sa.Float(), nullable=False),
        sa.Column("prediction_rounded", sa.Integer(), nullable=False),
        sa.Column("operational_capacity", sa.Integer(), nullable=True),
        sa.Column("validation_status", sa.String(length=64), nullable=False),
        sa.Column("is_stale", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_synthetic_data", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("inputs_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("prediction_raw >= 0", name=op.f("ck_ai_hospital_forecasts_prediction_non_negative")),
        sa.CheckConstraint("forecast_horizon_hours > 0", name=op.f("ck_ai_hospital_forecasts_horizon_positive")),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_ai_hospital_forecasts_hospital_id_hospitals"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_hospital_forecasts")),
    )
    op.create_index("ix_ai_forecasts_hospital_model_asof", "ai_hospital_forecasts", ["hospital_code", "model_name", "model_version", "as_of_timestamp_utc"], unique=False)
    op.create_index(op.f("ix_ai_hospital_forecasts_feature_hash"), "ai_hospital_forecasts", ["feature_hash"], unique=False)
    op.create_index(op.f("ix_ai_hospital_forecasts_hospital_code"), "ai_hospital_forecasts", ["hospital_code"], unique=False)
    op.create_index(op.f("ix_ai_hospital_forecasts_hospital_id"), "ai_hospital_forecasts", ["hospital_id"], unique=False)
    op.create_index(op.f("ix_ai_hospital_forecasts_model_name"), "ai_hospital_forecasts", ["model_name"], unique=False)
    op.create_index(op.f("ix_ai_hospital_forecasts_model_version"), "ai_hospital_forecasts", ["model_version"], unique=False)

    op.create_table(
        "replanning_events",
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("previous_execution_id", sa.String(length=128), nullable=True),
        sa.Column("new_execution_id", sa.String(length=128), nullable=True),
        sa.Column("previous_workflow_id", sa.String(length=128), nullable=True),
        sa.Column("new_workflow_id", sa.String(length=128), nullable=True),
        sa.Column("emergency_code", sa.String(length=128), nullable=False),
        sa.Column("emergency_id", sa.UUID(), nullable=True),
        sa.Column("trigger_type", sa.String(length=64), nullable=False),
        sa.Column("excluded_hospital_codes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("previous_hospital_code", sa.String(length=64), nullable=True),
        sa.Column("new_hospital_code", sa.String(length=64), nullable=True),
        sa.Column("replan_version", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("replanning_status", sa.String(length=64), nullable=False),
        sa.Column("solver_status", sa.String(length=64), nullable=True),
        sa.Column("reviewer_id", sa.String(length=128), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("change_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("requires_human_approval", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("automatic_dispatch_performed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("occurred_at_utc", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("replan_version >= 1", name=op.f("ck_replanning_events_replan_version_positive")),
        sa.ForeignKeyConstraint(
            ["emergency_id"],
            ["emergencies.id"],
            name=op.f("fk_replanning_events_emergency_id_emergencies"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_replanning_events")),
        sa.UniqueConstraint("event_id", name=op.f("uq_replanning_events_event_id")),
    )
    op.create_index(op.f("ix_replanning_events_emergency_code"), "replanning_events", ["emergency_code"], unique=False)
    op.create_index("ix_replanning_events_emergency_occurred", "replanning_events", ["emergency_code", "occurred_at_utc"], unique=False)
    op.create_index(op.f("ix_replanning_events_emergency_id"), "replanning_events", ["emergency_id"], unique=False)
    op.create_index(op.f("ix_replanning_events_event_id"), "replanning_events", ["event_id"], unique=False)
    op.create_index(op.f("ix_replanning_events_new_execution_id"), "replanning_events", ["new_execution_id"], unique=False)
    op.create_index(op.f("ix_replanning_events_previous_execution_id"), "replanning_events", ["previous_execution_id"], unique=False)
    op.create_index(op.f("ix_replanning_events_replanning_status"), "replanning_events", ["replanning_status"], unique=False)


def downgrade() -> None:
    """Drop only the three additive AI-engine tables."""
    op.drop_index(op.f("ix_replanning_events_replanning_status"), table_name="replanning_events")
    op.drop_index(op.f("ix_replanning_events_previous_execution_id"), table_name="replanning_events")
    op.drop_index(op.f("ix_replanning_events_new_execution_id"), table_name="replanning_events")
    op.drop_index(op.f("ix_replanning_events_event_id"), table_name="replanning_events")
    op.drop_index(op.f("ix_replanning_events_emergency_id"), table_name="replanning_events")
    op.drop_index("ix_replanning_events_emergency_occurred", table_name="replanning_events")
    op.drop_index(op.f("ix_replanning_events_emergency_code"), table_name="replanning_events")
    op.drop_table("replanning_events")

    op.drop_index(op.f("ix_ai_hospital_forecasts_model_version"), table_name="ai_hospital_forecasts")
    op.drop_index(op.f("ix_ai_hospital_forecasts_model_name"), table_name="ai_hospital_forecasts")
    op.drop_index(op.f("ix_ai_hospital_forecasts_hospital_id"), table_name="ai_hospital_forecasts")
    op.drop_index(op.f("ix_ai_hospital_forecasts_hospital_code"), table_name="ai_hospital_forecasts")
    op.drop_index(op.f("ix_ai_hospital_forecasts_feature_hash"), table_name="ai_hospital_forecasts")
    op.drop_index("ix_ai_forecasts_hospital_model_asof", table_name="ai_hospital_forecasts")
    op.drop_table("ai_hospital_forecasts")

    op.drop_index(op.f("ix_ai_executions_workflow_id"), table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_status"), table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_previous_execution_id"), table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_optimization_id"), table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_execution_id"), table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_emergency_id"), table_name="ai_executions")
    op.drop_index("ix_ai_executions_emergency_code_created", table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_emergency_code"), table_name="ai_executions")
    op.drop_index("ix_ai_executions_approval_status_created", table_name="ai_executions")
    op.drop_index(op.f("ix_ai_executions_approval_status"), table_name="ai_executions")
    op.drop_table("ai_executions")
