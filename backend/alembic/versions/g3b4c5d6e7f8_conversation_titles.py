"""Store independently generated conversation titles without changing deck inputs."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "g3b4c5d6e7f8"
down_revision = "f2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects", sa.Column("title_state", pg.JSONB(), nullable=False, server_default="{}")
    )


def downgrade():
    op.drop_column("projects", "title_state")
