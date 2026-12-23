"""Add server-side encrypted environment secrets, AI providers, spec rules, conversations, and memories.

Revision ID: 0003_secrets_providers_state
Revises: 0002_auth_and_projects
Create Date: 2026-12-23 16:15:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_secrets_providers_state"
down_revision = "0002_auth_and_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "environment_secrets",
        sa.Column("environment_id", sa.Text(), sa.ForeignKey("environments.id"), primary_key=True),
        sa.Column("kind", sa.Text(), primary_key=True),
        sa.Column("key_name", sa.Text(), primary_key=True),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )

    op.create_table(
        "ai_providers",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("ai_providers_by_project", "ai_providers", ["project_id"])

    op.create_table(
        "project_spec_rules",
        sa.Column("project_id", sa.Text(), primary_key=True),
        sa.Column("rules_json", sa.Text(), nullable=False),
        sa.Column("sections_json", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )

    op.create_table(
        "agent_conversations",
        sa.Column("project_id", sa.Text(), primary_key=True),
        sa.Column("user_id", sa.Text(), primary_key=True),
        sa.Column("turns_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )

    op.create_table(
        "agent_memories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("memory_key", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("agent_memories_scope_key_uq", "agent_memories", ["scope", "memory_key"], unique=True)
    op.create_index("agent_memories_by_scope", "agent_memories", ["scope"])


def downgrade() -> None:
    op.drop_index("agent_memories_by_scope", table_name="agent_memories")
    op.drop_index("agent_memories_scope_key_uq", table_name="agent_memories")
    op.drop_table("agent_memories")
    op.drop_table("agent_conversations")
    op.drop_table("project_spec_rules")
    op.drop_index("ai_providers_by_project", table_name="ai_providers")
    op.drop_table("ai_providers")
    op.drop_table("environment_secrets")
