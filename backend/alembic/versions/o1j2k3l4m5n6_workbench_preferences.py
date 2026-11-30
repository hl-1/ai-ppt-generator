"""Persist workbench naming and personal conversation preferences."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "o1j2k3l4m5n6"
down_revision = "n0i1j2k3l4m5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workbench_conversations", sa.Column("custom_title", sa.String(100)))
    op.add_column(
        "workbench_conversations",
        sa.Column("title_state", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column("workbench_conversations", sa.Column("pinned_at", sa.DateTime(timezone=True)))
    op.add_column(
        "workbench_conversations",
        sa.Column("is_unread", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    for column in ("is_unread", "pinned_at", "title_state", "custom_title"):
        op.drop_column("workbench_conversations", column)
