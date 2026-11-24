"""Persist project content, independent reviews and reusable preparation checkpoints."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "project_outlines",
        sa.Column("content_preparation", pg.JSONB(), nullable=False, server_default="{}"),
    )
    op.create_table(
        "image_content_checkpoints",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "project_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("project_id", "kind", "input_hash", name="uq_image_content_checkpoint"),
    )
    op.create_index(
        "ix_image_content_checkpoints_project_id", "image_content_checkpoints", ["project_id"]
    )


def downgrade():
    op.drop_column("project_outlines", "content_preparation")
    op.drop_table("image_content_checkpoints")
