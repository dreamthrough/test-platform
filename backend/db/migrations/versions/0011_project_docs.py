"""Add project_docs table for storing PRD, business rule, and architecture knowledge docs.

Revision ID: 0011_project_docs
Revises: 0010_environment_health
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0011_project_docs"
down_revision = "0010_environment_health"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_docs",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("doc_type", sa.Text(), nullable=False, server_default="prd"),
        sa.Column("source_name", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_sha256", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("project_docs_by_project", "project_docs", ["project_id", "updated_at"])
    op.create_index("project_docs_by_hash", "project_docs", ["project_id", "content_sha256"])


def downgrade() -> None:
    op.drop_index("project_docs_by_hash", table_name="project_docs")
    op.drop_index("project_docs_by_project", table_name="project_docs")
    op.drop_table("project_docs")
