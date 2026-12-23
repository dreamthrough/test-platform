"""Initial baseline schema compatible with PostgreSQL and SQLite.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-23 12:25:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "specs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_label", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("imported_at", sa.Text(), nullable=False),
        sa.Column("raw_json", sa.Text(), nullable=False),
        sa.Column("source_format", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("raw_document", sa.LargeBinary(), nullable=True),
        sa.Column("content_sha256", sa.Text(), nullable=True),
        sa.Column("content_size", sa.Integer(), nullable=True),
    )
    op.create_table(
        "endpoints",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("spec_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("operation_id", sa.Text(), nullable=True),
        sa.Column("tags_json", sa.Text(), nullable=False),
        sa.Column("security_json", sa.Text(), nullable=False),
        sa.Column("params_json", sa.Text(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=True),
        sa.Column("responses_json", sa.Text(), nullable=False),
        sa.Column("raw_definition_json", sa.Text(), nullable=True),
    )
    op.create_table(
        "spec_endpoints",
        sa.Column("spec_id", sa.Integer(), primary_key=True),
        sa.Column("endpoint_id", sa.Text(), primary_key=True),
    )
    op.create_table(
        "environments",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("auth_type", sa.Text(), nullable=False, server_default="bearer"),
        sa.Column("is_active", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("variables_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("updated_at", sa.Text(), nullable=True),
    )
    op.create_index(
        "active_environment",
        "environments",
        ["is_active"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = 1"),
    )
    op.create_table(
        "cases",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column(
            "priority",
            sa.Text(),
            sa.CheckConstraint("priority IN ('important', 'high', 'medium', 'low')", name="ck_cases_priority"),
            nullable=False,
            server_default="medium",
        ),
        sa.Column("endpoint_id", sa.Text(), nullable=True),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("query_json", sa.Text(), nullable=False),
        sa.Column("path_values_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("headers_json", sa.Text(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=True),
        sa.Column("expected_status", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auth_override", sa.Text(), nullable=True),
        sa.Column("request_definition_json", sa.Text(), nullable=True),
        sa.Column("steps_json", sa.Text(), nullable=True),
        sa.Column("environment_id", sa.Text(), sa.ForeignKey("environments.id"), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=True),
    )
    op.create_table(
        "case_drafts",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("batch_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column(
            "priority",
            sa.Text(),
            sa.CheckConstraint("priority IN ('important', 'high', 'medium', 'low')", name="ck_cases_priority"),
            nullable=False,
            server_default="medium",
        ),
        sa.Column("endpoint_id", sa.Text(), nullable=True),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("query_json", sa.Text(), nullable=False),
        sa.Column("path_values_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("headers_json", sa.Text(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=True),
        sa.Column("expected_status", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auth_override", sa.Text(), nullable=True),
        sa.Column("request_definition_json", sa.Text(), nullable=True),
        sa.Column("environment_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("promoted_case_id", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("steps_json", sa.Text(), nullable=True),
        sa.Column("endpoint_ids_json", sa.Text(), nullable=True),
    )
    op.create_index("case_drafts_by_batch", "case_drafts", ["batch_id"])
    op.create_index("case_drafts_by_status", "case_drafts", ["status"])

    op.create_table(
        "datasets",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("rows_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_table(
        "flows",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("endpoint_ids_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
    )
    op.create_table(
        "suites",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("suites_name_lower_uq", "suites", [sa.text("lower(name)")], unique=True)

    op.create_table(
        "suite_cases",
        sa.Column("suite_id", sa.Text(), sa.ForeignKey("suites.id"), primary_key=True),
        sa.Column("case_id", sa.Text(), sa.ForeignKey("cases.id"), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("suite_cases_by_case", "suite_cases", ["case_id"])

    op.create_table(
        "runs",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("case_total", sa.Integer(), nullable=False),
        sa.Column("pass_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fail_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("environment_name", sa.Text(), nullable=False),
        sa.Column("started_at", sa.Text(), nullable=False),
        sa.Column("finished_at", sa.Text(), nullable=True),
        sa.Column("results_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False, server_default="接口回归计划"),
        sa.Column("kind", sa.Text(), nullable=False, server_default="cases"),
        sa.Column("allure_status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("allure_error", sa.Text(), nullable=True),
    )
    op.create_table(
        "agent_tasks",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("request_id", sa.Text(), unique=True, nullable=True),
        sa.Column("request_hash", sa.Text(), nullable=True),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("intent", sa.Text(), nullable=False),
        sa.Column("batch_id", sa.Text(), unique=True, nullable=True),
        sa.Column("proposal_json", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("run_id", sa.Text(), unique=True, nullable=True),
        sa.Column("approved_at", sa.Text(), nullable=True),
        sa.Column("worker_pid", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("task_recency", "agent_tasks", [sa.text("updated_at DESC")])

    op.create_table(
        "agent_task_retries",
        sa.Column("parent_id", sa.Text(), primary_key=True),
        sa.Column("child_id", sa.Text(), unique=True, nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("environment_id", sa.Text(), nullable=False),
        sa.Column("case_ids_json", sa.Text(), nullable=False),
        sa.Column("uncertain_count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "agent_task_plans",
        sa.Column("task_id", sa.Text(), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("selection_json", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("preview_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_table(
        "agent_task_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("task_events_by_task", "agent_task_events", ["task_id", "id"])


def downgrade() -> None:
    op.drop_index("task_events_by_task", table_name="agent_task_events")
    op.drop_table("agent_task_events")
    op.drop_table("agent_task_plans")
    op.drop_table("agent_task_retries")
    op.drop_index("task_recency", table_name="agent_tasks")
    op.drop_table("agent_tasks")
    op.drop_table("runs")
    op.drop_index("suite_cases_by_case", table_name="suite_cases")
    op.drop_table("suite_cases")
    op.drop_index("suites_name_lower_uq", table_name="suites")
    op.drop_table("suites")
    op.drop_table("flows")
    op.drop_table("datasets")
    op.drop_index("case_drafts_by_status", table_name="case_drafts")
    op.drop_index("case_drafts_by_batch", table_name="case_drafts")
    op.drop_table("case_drafts")
    op.drop_table("cases")
    op.drop_index("active_environment", table_name="environments")
    op.drop_table("environments")
    op.drop_table("spec_endpoints")
    op.drop_table("endpoints")
    op.drop_table("specs")
