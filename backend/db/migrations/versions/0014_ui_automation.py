"""Add Playwright UI automation tables: ui_pages, ui_elements, ui_cases, ui_runs.

Revision ID: 0014_ui_automation
Revises: 0013_defects_and_doc_chunks
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0014_ui_automation"
down_revision = "0013_defects_and_doc_chunks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ui_pages" not in tables:
        op.create_table(
            "ui_pages",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("url_path", sa.Text(), nullable=False, server_default="/"),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("ui_pages_by_project", "ui_pages", ["project_id"])

    if "ui_elements" not in tables:
        op.create_table(
            "ui_elements",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("page_id", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("locator_type", sa.Text(), nullable=False, server_default="css"),
            sa.Column("locator_value", sa.Text(), nullable=False),
            sa.Column("fallback_locators_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("ui_elements_by_page", "ui_elements", ["project_id", "page_id"])

    if "ui_cases" not in tables:
        op.create_table(
            "ui_cases",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("start_url", sa.Text(), nullable=False, server_default=""),
            sa.Column("steps_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("tags_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("last_status", sa.Text(), nullable=True),
            sa.Column("last_run_id", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("ui_cases_by_project", "ui_cases", ["project_id", "updated_at"])

    if "ui_runs" not in tables:
        op.create_table(
            "ui_runs",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("case_id", sa.Text(), nullable=False),
            sa.Column("case_name", sa.Text(), nullable=False),
            sa.Column("environment_name", sa.Text(), nullable=False, server_default=""),
            sa.Column("base_url", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
            sa.Column("step_results_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("healed_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("started_at", sa.Text(), nullable=False),
            sa.Column("finished_at", sa.Text(), nullable=True),
        )
        op.create_index("ui_runs_by_project", "ui_runs", ["project_id", "started_at"])
        op.create_index("ui_runs_by_case", "ui_runs", ["case_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for name in ("ui_runs", "ui_cases", "ui_elements", "ui_pages"):
        if name in tables:
            op.drop_table(name)
