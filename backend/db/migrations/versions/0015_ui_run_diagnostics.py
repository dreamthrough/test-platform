"""Add diagnostics_json column on ui_runs to persist consoleErrors and failedRequests.

Revision ID: 0015_ui_run_diagnostics
Revises: 0014_ui_automation
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0015_ui_run_diagnostics"
down_revision = "0014_ui_automation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "ui_runs" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("ui_runs")}
    if "diagnostics_json" not in cols:
        op.add_column(
            "ui_runs",
            sa.Column("diagnostics_json", sa.Text(), nullable=False, server_default="{}"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "ui_runs" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("ui_runs")}
    if "diagnostics_json" in cols:
        with op.batch_alter_table("ui_runs") as batch:
            batch.drop_column("diagnostics_json")
