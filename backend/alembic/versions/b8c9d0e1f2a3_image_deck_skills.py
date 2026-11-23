"""Add image deck selection and durable image-page state."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "b8c9d0e1f2a3"
down_revision = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects",
        sa.Column("generation_method", sa.String(32), nullable=False, server_default="native"),
    )
    op.add_column("projects", sa.Column("skill_style", sa.String(100)))
    op.add_column(
        "projects",
        sa.Column("image_deck", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade():
    op.drop_column("projects", "image_deck")
    op.drop_column("projects", "skill_style")
    op.drop_column("projects", "generation_method")
