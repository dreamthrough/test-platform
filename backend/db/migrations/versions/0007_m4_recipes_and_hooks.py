"""Add M4 data_recipes table and setup/teardown recipe hooks on suites and test_plans.

Revision ID: 0007_m4_recipes_and_hooks
Revises: 0006_m3_assertions_diff_healing
Create Date: 2026-12-23
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0007_m4_recipes_and_hooks"
down_revision = "0006_m3_assertions_diff_healing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "data_recipes",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("environment_id", sa.Text(), nullable=True),
        sa.Column("steps_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("data_recipes_by_project", "data_recipes", ["project_id", "kind"])

    op.add_column("suites", sa.Column("setup_recipe_id", sa.Text(), nullable=True))
    op.add_column("suites", sa.Column("teardown_recipe_id", sa.Text(), nullable=True))
    op.add_column("test_plans", sa.Column("setup_recipe_id", sa.Text(), nullable=True))
    op.add_column("test_plans", sa.Column("teardown_recipe_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("test_plans") as batch:
        batch.drop_column("teardown_recipe_id")
        batch.drop_column("setup_recipe_id")
    with op.batch_alter_table("suites") as batch:
        batch.drop_column("teardown_recipe_id")
        batch.drop_column("setup_recipe_id")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS suites_project_name_lower_uq ON suites(project_id, lower(name))"
    )
    op.drop_index("data_recipes_by_project", table_name="data_recipes")
    op.drop_table("data_recipes")
