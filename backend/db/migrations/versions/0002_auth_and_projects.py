"""Add users, projects, project_members, api_tokens, and project_id scoping.

Revision ID: 0002_auth_and_projects
Revises: 0001_initial_schema
Create Date: 2026-12-23 16:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_auth_and_projects"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

PROJECT_SCOPED_TABLES = (
    "specs",
    "endpoints",
    "environments",
    "cases",
    "case_drafts",
    "datasets",
    "flows",
    "suites",
    "runs",
    "agent_tasks",
)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False, server_default="member"),
        sa.Column("is_active", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("users_username_lower_uq", "users", [sa.text("lower(username)")], unique=True)
    op.create_index(
        "users_email_lower_uq",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        sqlite_where=sa.text("email IS NOT NULL"),
        postgresql_where=sa.text("email IS NOT NULL"),
    )

    op.create_table(
        "projects",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("projects_slug_lower_uq", "projects", [sa.text("lower(slug)")], unique=True)

    op.create_table(
        "project_members",
        sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("user_id", sa.Text(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("role", sa.Text(), nullable=False, server_default="qa"),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("project_members_by_user", "project_members", ["user_id"])

    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("token_prefix", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.Text(), unique=True, nullable=False),
        sa.Column("scopes_json", sa.Text(), nullable=False, server_default='["read","run"]'),
        sa.Column("expires_at", sa.Text(), nullable=True),
        sa.Column("last_used_at", sa.Text(), nullable=True),
        sa.Column("revoked_at", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_index("api_tokens_by_project", "api_tokens", ["project_id"])

    for table_name in PROJECT_SCOPED_TABLES:
        op.add_column(table_name, sa.Column("project_id", sa.Text(), nullable=False, server_default="default"))
    op.add_column("runs", sa.Column("created_by", sa.Text(), nullable=True))
    op.add_column("agent_tasks", sa.Column("created_by", sa.Text(), nullable=True))

    op.drop_index("active_environment", table_name="environments")
    op.create_index(
        "active_environment_by_project",
        "environments",
        ["project_id", "is_active"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = 1"),
    )
    op.drop_index("suites_name_lower_uq", table_name="suites")
    op.create_index(
        "suites_project_name_lower_uq",
        "suites",
        ["project_id", sa.text("lower(name)")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("suites_project_name_lower_uq", table_name="suites")
    op.create_index("suites_name_lower_uq", "suites", [sa.text("lower(name)")], unique=True)
    op.drop_index("active_environment_by_project", table_name="environments")
    op.create_index(
        "active_environment",
        "environments",
        ["is_active"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = 1"),
    )

    op.drop_column("agent_tasks", "created_by")
    op.drop_column("runs", "created_by")
    for table_name in reversed(PROJECT_SCOPED_TABLES):
        op.drop_column(table_name, "project_id")

    op.drop_index("api_tokens_by_project", table_name="api_tokens")
    op.drop_table("api_tokens")
    op.drop_index("project_members_by_user", table_name="project_members")
    op.drop_table("project_members")
    op.drop_index("projects_slug_lower_uq", table_name="projects")
    op.drop_table("projects")
    op.drop_index("users_email_lower_uq", table_name="users")
    op.drop_index("users_username_lower_uq", table_name="users")
    op.drop_table("users")
