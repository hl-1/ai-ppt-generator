"""Record verified, immutable project PPTX versions."""

import sqlalchemy as sa

from alembic import op

revision = "s5n6o7p8q9r0"
down_revision = "r4m5n6o7p8q9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(24), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "project_id", "format", "content_fingerprint", name="uq_project_artifact_content"
        ),
    )
    op.create_index("ix_project_artifacts_project_id", "project_artifacts", ["project_id"])
    op.create_index("ix_project_artifacts_user_id", "project_artifacts", ["user_id"])


def downgrade():
    op.drop_table("project_artifacts")
