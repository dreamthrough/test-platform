"""Add durable job_queue table for bounded worker execution and lease recovery.

Revision ID: 0004_job_queue
Revises: 0003_secrets_providers_state
Create Date: 2026-12-23 16:25:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_job_queue"
down_revision = "0003_secrets_providers_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_queue",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("environment_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), unique=True, nullable=False),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("batch_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("payload_ciphertext", sa.Text(), nullable=True),
        sa.Column("worker_id", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("started_at", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.Text(), nullable=True),
    )
    op.create_index("job_queue_status_created", "job_queue", ["status", "created_at"])
    op.create_index("job_queue_env_status", "job_queue", ["environment_id", "status"])


def downgrade() -> None:
    op.drop_index("job_queue_env_status", table_name="job_queue")
    op.drop_index("job_queue_status_created", table_name="job_queue")
    op.drop_table("job_queue")
