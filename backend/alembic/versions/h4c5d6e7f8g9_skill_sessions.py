"""Persist slash Skill conversations and pending user choices."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "h4c5d6e7f8g9"
down_revision = "g3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects", sa.Column("skill_session", pg.JSONB(), nullable=False, server_default="{}")
    )


def downgrade():
    op.drop_column("projects", "skill_session")
