"""Add health_json column to environments table for real gateway health check results.

Revision ID: 0010_environment_health
Revises: 0009_run_execution_context
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0010_environment_health"
down_revision = "0009_run_execution_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("environments", sa.Column("health_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("environments") as batch:
        batch.drop_column("health_json")
