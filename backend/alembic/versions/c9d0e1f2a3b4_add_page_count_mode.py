"""Persist fixed or AI-planned page counts; existing projects keep fixed counts."""

import sqlalchemy as sa

from alembic import op

revision = "c9d0e1f2a3b4"
down_revision = "b8c9d0e1f2a3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects",
        sa.Column("page_count_mode", sa.String(16), nullable=False, server_default="fixed"),
    )


def downgrade():
    op.drop_column("projects", "page_count_mode")
