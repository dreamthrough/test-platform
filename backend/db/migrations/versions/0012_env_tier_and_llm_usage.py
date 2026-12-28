"""Add env_tier column on environments and llm_usage ledger table.

Revision ID: 0012_env_tier_and_llm_usage
Revises: 0011_project_docs
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0012_env_tier_and_llm_usage"
down_revision = "0011_project_docs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "environments",
        sa.Column("env_tier", sa.Text(), nullable=False, server_default="test"),
    )
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("model", sa.Text(), nullable=False, server_default=""),
        sa.Column("stage", sa.Text(), nullable=False, server_default="chat"),
        sa.Column("prompt_chars", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_chars", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("est_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ok", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("llm_usage_by_project", "llm_usage", ["project_id", "created_at"])


def downgrade() -> None:
    op.drop_index("llm_usage_by_project", table_name="llm_usage")
    op.drop_table("llm_usage")
    with op.batch_alter_table("environments") as batch:
        batch.drop_column("env_tier")
