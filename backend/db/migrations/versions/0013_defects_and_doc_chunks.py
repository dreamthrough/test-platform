"""Add project_doc_chunks and defects tables for chunked knowledge retrieval and bug tracking.

Revision ID: 0013_defects_and_doc_chunks
Revises: 0012_env_tier_and_llm_usage
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0013_defects_and_doc_chunks"
down_revision = "0012_env_tier_and_llm_usage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "project_doc_chunks" not in tables:
        op.create_table(
            "project_doc_chunks",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("doc_id", sa.Text(), nullable=False),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("chunk_index", sa.Integer(), nullable=False),
            sa.Column("heading", sa.Text(), nullable=False, server_default=""),
            sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.Text(), nullable=False),
        )
        op.create_index("project_doc_chunks_by_doc", "project_doc_chunks", ["doc_id", "chunk_index"])
        op.create_index("project_doc_chunks_by_project", "project_doc_chunks", ["project_id", "doc_id"])

    if "defects" not in tables:
        op.create_table(
            "defects",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("severity", sa.Text(), nullable=False, server_default="major"),
            sa.Column("status", sa.Text(), nullable=False, server_default="open"),
            sa.Column("run_id", sa.Text(), nullable=True),
            sa.Column("case_id", sa.Text(), nullable=True),
            sa.Column("case_name", sa.Text(), nullable=False, server_default=""),
            sa.Column("endpoint_path", sa.Text(), nullable=False, server_default=""),
            sa.Column("method", sa.Text(), nullable=False, server_default=""),
            sa.Column("environment_name", sa.Text(), nullable=False, server_default=""),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("evidence_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("verification_run_id", sa.Text(), nullable=True),
            sa.Column("created_by", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("defects_by_project", "defects", ["project_id", "status", "created_at"])
        op.create_index("defects_by_run", "defects", ["run_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "defects" in tables:
        op.drop_index("defects_by_run", table_name="defects")
        op.drop_index("defects_by_project", table_name="defects")
        op.drop_table("defects")
    if "project_doc_chunks" in tables:
        op.drop_index("project_doc_chunks_by_project", table_name="project_doc_chunks")
        op.drop_index("project_doc_chunks_by_doc", table_name="project_doc_chunks")
        op.drop_table("project_doc_chunks")
