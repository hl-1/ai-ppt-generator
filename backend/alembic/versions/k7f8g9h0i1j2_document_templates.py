"""Store user-owned, versioned document templates."""

import sqlalchemy as sa

from alembic import op

revision = "k7f8g9h0i1j2"
down_revision = "j6e7f8g9h0i1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "document_templates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "file_id",
            sa.Uuid(),
            sa.ForeignKey("document_files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("template_id", "version"),
    )
    op.create_index("ix_document_templates_user_id", "document_templates", ["user_id"])


def downgrade():
    op.drop_table("document_templates")
