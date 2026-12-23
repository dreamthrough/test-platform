"""Add test_plans and plan_triggers tables for Cron scheduling, CI gates, and notifications.

Revision ID: 0005_plans_ci_notifications
Revises: 0004_job_queue
Create Date: 2026-12-23 16:30:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005_plans_ci_notifications"
down_revision = "0004_job_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "test_plans",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("environment_id", sa.Text(), sa.ForeignKey("environments.id"), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_ids_json", sa.Text(), nullable=False),
        sa.Column("cron_expr", sa.Text(), nullable=True),
        sa.Column("timezone", sa.Text(), nullable=False, server_default="Asia/Shanghai"),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("concurrency_policy", sa.Text(), nullable=False, server_default="skip"),
        sa.Column("pass_rate_threshold", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("notify_channel", sa.Text(), nullable=False, server_default="none"),
        sa.Column("notify_on", sa.Text(), nullable=False, server_default="failure"),
        sa.Column("notify_webhook_ciphertext", sa.Text(), nullable=True),
        sa.Column("last_triggered_at", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("test_plans_by_project", "test_plans", ["project_id"])
    op.create_index("test_plans_cron_enabled", "test_plans", ["enabled", "cron_expr"])

    op.create_table(
        "plan_triggers",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("plan_id", sa.Text(), sa.ForeignKey("test_plans.id"), nullable=False),
        sa.Column("trigger_type", sa.Text(), nullable=False),
        sa.Column("trigger_key", sa.Text(), unique=True, nullable=True),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="triggered"),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("notified_at", sa.Text(), nullable=True),
        sa.Column("notify_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("plan_triggers_by_plan", "plan_triggers", ["plan_id", "created_at"])
    op.create_index("plan_triggers_by_run", "plan_triggers", ["run_id"])


def downgrade() -> None:
    op.drop_index("plan_triggers_by_run", table_name="plan_triggers")
    op.drop_index("plan_triggers_by_plan", table_name="plan_triggers")
    op.drop_table("plan_triggers")
    op.drop_index("test_plans_cron_enabled", table_name="test_plans")
    op.drop_index("test_plans_by_project", table_name="test_plans")
    op.drop_table("test_plans")
