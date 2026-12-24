"""Add context_json column to runs table for execution environment and auth summary snapshots.

Revision ID: 0009_run_execution_context
Revises: 0008_project_workspace_meta
Create Date: 2026-12-23
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0009_run_execution_context"
down_revision = "0008_project_workspace_meta"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("context_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("runs") as batch:
        batch.drop_column("context_json")
