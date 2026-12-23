"""Add M3 assertions_json columns, spec_diffs table, and healing_proposals table.

Revision ID: 0006_m3_assertions_diff_healing
Revises: 0005_plans_ci_notifications
Create Date: 2026-12-23
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0006_m3_assertions_diff_healing"
down_revision = "0005_plans_ci_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cases", sa.Column("assertions_json", sa.Text(), nullable=False, server_default="[]"))
    op.add_column("case_drafts", sa.Column("assertions_json", sa.Text(), nullable=False, server_default="[]"))

    op.create_table(
        "spec_diffs",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("spec_id", sa.Integer(), sa.ForeignKey("specs.id"), nullable=False),
        sa.Column("previous_spec_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_label", sa.Text(), nullable=False, server_default=""),
        sa.Column("added_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("removed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("changed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("breaking_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("impacted_case_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("diff_json", sa.Text(), nullable=False),
        sa.Column("impacted_cases_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("spec_diffs_by_project", "spec_diffs", ["project_id", "created_at"])

    op.create_table(
        "healing_proposals",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("case_name", sa.Text(), nullable=False),
        sa.Column("classification", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False, server_default="medium"),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=False, server_default=""),
        sa.Column("patch_json", sa.Text(), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("after_json", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("verification_run_id", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("healing_proposals_by_project", "healing_proposals", ["project_id", "created_at"])
    op.create_index("healing_proposals_by_run", "healing_proposals", ["run_id"])


def downgrade() -> None:
    op.drop_index("healing_proposals_by_run", table_name="healing_proposals")
    op.drop_index("healing_proposals_by_project", table_name="healing_proposals")
    op.drop_table("healing_proposals")

    op.drop_index("spec_diffs_by_project", table_name="spec_diffs")
    op.drop_table("spec_diffs")

    with op.batch_alter_table("case_drafts") as batch:
        batch.drop_column("assertions_json")
    with op.batch_alter_table("cases") as batch:
        batch.drop_column("assertions_json")
