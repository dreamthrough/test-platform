"""Add business_line, color, and archived_at columns to projects for workspace hubs.

Revision ID: 0008_project_workspace_meta
Revises: 0007_m4_recipes_and_hooks
Create Date: 2026-12-23
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0008_project_workspace_meta"
down_revision = "0007_m4_recipes_and_hooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("business_line", sa.Text(), nullable=False, server_default=""))
    op.add_column("projects", sa.Column("color", sa.Text(), nullable=False, server_default="#1d4ed8"))
    op.add_column("projects", sa.Column("archived_at", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("archived_at")
        batch.drop_column("color")
        batch.drop_column("business_line")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS projects_slug_lower_uq ON projects(lower(slug))")
